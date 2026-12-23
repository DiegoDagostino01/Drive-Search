use super::*;
use std::io::Write;
use zip::write::SimpleFileOptions;

fn segments(format: Format, data: Vec<u8>) -> Result<Vec<Segment>> {
    let mut all = Vec::new();
    extract(format, data, &mut |s| { all.push(s); ControlFlow::Continue(()) })?;
    Ok(all)
}

fn pairs(format: Format, data: Vec<u8>) -> Vec<(String, String)> {
    segments(format, data).unwrap().into_iter().map(|s| (s.text, s.location)).collect()
}

fn check(format: Format, data: Vec<u8>, expected: &[(&str, &str)]) {
    let expected: Vec<_> = expected.iter().map(|(t, l)| (t.to_string(), l.to_string())).collect();
    assert_eq!(pairs(format, data), expected);
}

fn package(parts: &[(&str, &str)]) -> Vec<u8> {
    let mut zip = zip::ZipWriter::new(Cursor::new(Vec::new()));
    for (name, text) in parts {
        zip.start_file(*name, SimpleFileOptions::default()).unwrap();
        zip.write_all(text.as_bytes()).unwrap();
    }
    zip.finish().unwrap().into_inner()
}

fn word(body: &str) -> String {
    format!(r#"<w:document xmlns:w="w" xmlns:mc="mc" xmlns:v="v"><w:body>{body}</w:body></w:document>"#)
}

fn p(text: &str) -> String {
    format!("<w:p><w:r><w:t>{text}</w:t></w:r></w:p>")
}

fn rels(items: &[(&str, &str, &str)]) -> String {
    let items: String = items.iter().map(|(id, kind, target)| format!(r#"<Relationship Id="{id}" Type="http://x/{kind}" Target="{target}"/>"#)).collect();
    format!(r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{items}</Relationships>"#)
}

#[test]
fn text_encodings_and_line_endings() {
    check(Format::Text, b"\xEF\xBB\xBFone\r\n\r\nthree\rfour".to_vec(), &[("one", "line 1"), ("three", "line 3"), ("four", "line 4")]);
    check(Format::Text, b"25 \xB0C".to_vec(), &[("25 °C", "line 1")]);
    let utf16: Vec<u8> = "\u{FEFF}pump\r\nvalve".encode_utf16().flat_map(u16::to_le_bytes).collect();
    check(Format::Text, utf16, &[("pump", "line 1"), ("valve", "line 2")]);
}

#[test]
fn docx_paragraphs_and_tables() {
    let cell = |props: &str, text: &str| format!("<w:tc><w:tcPr>{props}</w:tcPr>{}</w:tc>", p(text));
    let body = [
        p("first"),
        "<w:p/>".into(),
        "<w:p><w:pPr><w:tabs><w:tab/></w:tabs></w:pPr><w:r><w:t>one</w:t><w:tab/><w:t>two</w:t><w:br/><w:t>A</w:t><w:noBreakHyphen/><w:t>1</w:t></w:r></w:p>".into(),
        format!("<w:tbl><w:tr>{}{}</w:tr>", cell(r#"<w:gridSpan w:val="2"/>"#, "wide"), cell("", "C1")),
        format!("<w:tr>{}{}</w:tr></w:tbl>", cell("<w:vMerge/>", ""), cell("", "b2")),
        p("after"),
    ];
    check(Format::Docx, package(&[("word/document.xml", &word(&body.concat()))]), &[
        ("first", "paragraph 1"),
        ("one\ttwo\nA-1", "paragraph 3"),
        ("wide", "table 1 row 1 col 1"),
        ("C1", "table 1 row 1 col 3"),
        ("wide | C1", "table 1 row 1"),
        ("b2", "table 1 row 2 col 2"),
        ("after", "paragraph 4"),
    ]);
}

/// Places the Python version did not look.
#[test]
fn docx_content_controls_revisions_text_boxes_and_headers() {
    let boxed = format!("<w:txbxContent>{}</w:txbxContent>", p("in box"));
    let body = [
        format!("<w:sdt><w:sdtContent>{}</w:sdtContent></w:sdt>", p("control")),
        "<w:p><w:ins><w:r><w:t>added</w:t></w:r></w:ins><w:del><w:r><w:delText>gone</w:delText></w:r></w:del></w:p>".into(),
        "<w:p><w:hyperlink><w:r><w:t>linked</w:t></w:r></w:hyperlink></w:p>".into(),
        format!("<w:p><w:r><w:t>anchor</w:t><mc:AlternateContent><mc:Choice>{boxed}</mc:Choice><mc:Fallback>{boxed}</mc:Fallback></mc:AlternateContent></w:r></w:p>"),
        format!("<w:tbl><w:tr><w:tc><w:tbl><w:tr><w:tc>{}</w:tc></w:tr></w:tbl></w:tc></w:tr></w:tbl>", p("nested")),
    ];
    let parts = package(&[
        ("word/document.xml", &word(&body.concat())),
        ("word/_rels/document.xml.rels", &rels(&[("a", "header", "header1.xml"), ("b", "footnotes", "/word/footnotes.xml")])),
        ("word/header1.xml", &format!(r#"<w:hdr xmlns:w="w">{}</w:hdr>"#, p("39-0097"))),
        ("word/footnotes.xml", &format!(r#"<w:footnotes xmlns:w="w"><w:footnote>{}</w:footnote></w:footnotes>"#, p("note"))),
    ]);
    check(Format::Docx, parts, &[
        ("control", "paragraph 1"),
        ("added", "paragraph 2"),
        ("linked", "paragraph 3"),
        ("anchor", "paragraph 4"),
        ("in box", "paragraph 5"),
        ("nested", "table 1 row 1 col 1"),
        ("39-0097", "header paragraph 1"),
        ("note", "footnote paragraph 1"),
    ]);
}

#[test]
fn pptx_slide_order_groups_tables_and_notes() {
    let body = |text: &str| format!("<p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody>");
    let slide = |shapes: &str| format!(r#"<p:sld xmlns:p="p" xmlns:a="a"><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>"#);
    let cell = |text: &str| format!("<a:tc>{}</a:tc>", body(text));
    let table = format!("<p:graphicFrame><a:tbl><a:tr>{}{}</a:tr></a:tbl></p:graphicFrame>", cell("k"), cell("v"));
    let external = r#"<Relationship Id="r9" Type="http://x/slide" Target="https://example.com/x" TargetMode="External"/></Relationships>"#;
    let parts = package(&[
        ("ppt/presentation.xml", r#"<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst><p:sldId id="1" r:id="r2"/><p:sldId id="2" r:id="r9"/><p:sldId id="3" r:id="r1"/></p:sldIdLst></p:presentation>"#),
        ("ppt/_rels/presentation.xml.rels", &rels(&[("r1", "slide", "slides/slide1.xml"), ("r2", "slide", "/ppt/slides/slide2.xml")]).replace("</Relationships>", external)),
        ("ppt/slides/slide1.xml", &slide(&format!("<p:grpSp><p:sp>{}</p:sp></p:grpSp>{table}", body("grouped")))),
        ("ppt/slides/slide2.xml", &slide(&format!("<p:sp>{}</p:sp>", body("shown first")))),
        ("ppt/slides/_rels/slide2.xml.rels", &rels(&[("n", "notesSlide", "../notesSlides/notesSlide1.xml")])),
        ("ppt/notesSlides/notesSlide1.xml", &slide(&format!("<p:sp>{}</p:sp>", body("say this")))),
    ]);
    check(Format::Pptx, parts, &[
        ("shown first", "slide 1"),
        ("say this", "slide 1 notes"),
        ("grouped", "slide 2"),
        ("k", "slide 2"),
        ("v", "slide 2"),
        ("k | v", "slide 2 table row 1"),
    ]);
}

const WORKBOOK: &str = r#"<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>"#;

fn workbook(rows: &str) -> Vec<u8> {
    let rels = rels(&[]).replace("</Relationships>", r#"<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>"#);
    let sheet = format!(r#"<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows}</sheetData></worksheet>"#);
    let root = r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>"#;
    package(&[("_rels/.rels", root), ("xl/workbook.xml", WORKBOOK), ("xl/_rels/workbook.xml.rels", &rels), ("xl/worksheets/sheet1.xml", &sheet)])
}

#[test]
fn xlsx_values_errors_and_far_corners() {
    let rows = r##"<row r="4"><c r="C4" t="inlineStr"><is><t> far </t></is></c><c r="D4" t="e"><v>#N/A</v></c></row>
        <row r="5"><c r="C5"><v>42.0</v></c><c r="D5"><v>0.5</v></c><c r="E5" t="b"><v>1</v></c></row>
        <row r="1048576"><c r="XFD1048576"><v>7</v></c></row>"##;
    check(Format::Xlsx, workbook(rows), &[
        ("far", "sheet 'Data' cell C4"),
        ("#N/A", "sheet 'Data' cell D4"),
        ("far | #N/A", "sheet 'Data' row 4"),
        ("42", "sheet 'Data' cell C5"),
        ("0.5", "sheet 'Data' cell D5"),
        ("TRUE", "sheet 'Data' cell E5"),
        ("42 | 0.5 | TRUE", "sheet 'Data' row 5"),
        ("7", "sheet 'Data' cell XFD1048576"),
    ]);
}

#[test]
fn xlsx_dates_and_hidden_sheets() {
    let mut book = rust_xlsxwriter::Workbook::new();
    let format = |f: &str| rust_xlsxwriter::Format::new().set_num_format(f);
    let sheet = book.add_worksheet();
    sheet.write_number_with_format(0, 0, 45296.0, &format("yyyy-mm-dd")).unwrap();
    sheet.write_number_with_format(1, 0, 45296.5625, &format("yyyy-mm-dd hh:mm")).unwrap();
    sheet.write_number_with_format(2, 0, 0.395_833_333_333, &format("hh:mm")).unwrap();
    book.add_worksheet().set_name("Hidden").unwrap().set_hidden(true).write_string(0, 0, "secret").unwrap();
    let texts: Vec<_> = pairs(Format::Xlsx, book.save_to_buffer().unwrap()).into_iter().map(|p| p.0).collect();
    assert_eq!(texts, ["2024-01-05", "2024-01-05 13:30:00", "09:30:00", "secret"]);
}

/// A minimal BIFF8 workbook: one sheet with a label and two numbers.
fn legacy_workbook() -> Vec<u8> {
    let record = |id: u16, body: &[u8]| [&id.to_le_bytes()[..], &(body.len() as u16).to_le_bytes(), body].concat();
    let cell = |row: u16, column: u16| [row.to_le_bytes(), column.to_le_bytes(), [0, 0]].concat();
    let start = |kind: u16| record(0x809, &[&0x600u16.to_le_bytes()[..], &kind.to_le_bytes(), &[0; 12]].concat());
    let end = record(0x0A, &[]);
    let sheet_entry = |offset: u32| record(0x85, &[&offset.to_le_bytes()[..], &[0, 0, 4, 0], b"Data"].concat());
    let offset = (start(5).len() + sheet_entry(0).len() + end.len()) as u32;
    let label = record(0x204, &[&cell(11, 0)[..], &[7, 0, 0], b"reprime"].concat());
    let number = |column, value: f64| record(0x203, &[&cell(11, column)[..], &value.to_le_bytes()].concat());
    let stream = [start(5), sheet_entry(offset), end.clone(), start(0x10), label, number(1, 42.0), number(2, 0.5), end].concat();
    ole_file("Workbook", &stream)
}

fn ole_file(stream: &str, data: &[u8]) -> Vec<u8> {
    let mut file = cfb::CompoundFile::create(Cursor::new(Vec::new())).unwrap();
    file.create_stream(stream).unwrap().write_all(data).unwrap();
    file.flush().unwrap();
    file.into_inner().into_inner()
}

#[test]
fn xls_cells() {
    check(Format::Xls, legacy_workbook(), &[
        ("reprime", "sheet 'Data' cell A12"),
        ("42", "sheet 'Data' cell B12"),
        ("0.5", "sheet 'Data' cell C12"),
        ("reprime | 42 | 0.5", "sheet 'Data' row 12"),
    ]);
}

#[test]
fn doc_and_ppt_readable_text() {
    let utf16: Vec<u8> = "Reprime sequence".encode_utf16().flat_map(u16::to_le_bytes).collect();
    let raw = [b"\0\x01ab\x02", utf16.as_slice(), b"\xFF\0\xFE", b"shut off valve", b"\0\x04"].concat();
    check(Format::Doc, ole_file("WordDocument", &raw), &[("Reprime sequence shut off valve", "document body")]);
    check(Format::Ppt, ole_file("PowerPoint Document", &raw), &[("Reprime sequence shut off valve", "slide text")]);
    assert!(segments(Format::Doc, ole_file("Other", &raw)).is_err());
}

fn minimal_pdf(pages: &[&str]) -> Vec<u8> {
    let mut objects = vec!["<</Type/Catalog/Pages 2 0 R>>".to_owned(), String::new(), "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>".to_owned()];
    let mut kids = String::new();
    for text in pages {
        let id = objects.len() + 1;
        kids += &format!("{id} 0 R ");
        objects.push(format!("<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Resources<</Font<</F1 3 0 R>>>>/Contents {} 0 R>>", id + 1));
        let stream = format!("BT /F1 12 Tf 72 700 Td ({text}) Tj ET");
        objects.push(format!("<</Length {}>>stream\n{stream}\nendstream", stream.len()));
    }
    objects[1] = format!("<</Type/Pages/Kids[{kids}]/Count {}>>", pages.len());
    let mut pdf = "%PDF-1.4\n".to_owned();
    let mut offsets = String::new();
    for (i, object) in objects.iter().enumerate() {
        offsets += &format!("{:010} 00000 n \n", pdf.len());
        pdf += &format!("{} 0 obj\n{object}\nendobj\n", i + 1);
    }
    let (start, size) = (pdf.len(), objects.len() + 1);
    pdf += &format!("xref\n0 {size}\n0000000000 65535 f \n{offsets}trailer<</Size {size}/Root 1 0 R>>\nstartxref\n{start}\n%%EOF");
    pdf.into_bytes()
}

#[test]
fn pdf_pages() {
    let found = pairs(Format::Pdf, minimal_pdf(&["intro page", "please reprime the pump"]));
    assert_eq!(found.len(), 2);
    assert_eq!(found[1].1, "page 2");
    assert!(found[1].0.contains("please reprime the pump"), "{found:?}");
}

#[test]
fn damaged_files_are_errors() {
    use Format::*;
    for format in [Pdf, Docx, Xlsx, Xls, Pptx, Doc, Ppt] {
        for data in [&b""[..], b"PK\x03\x04 nope", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\0\0\0\0", b"%PDF-1.7 nope"] {
            assert!(!segments(format, data.to_vec()).is_ok_and(|s| !s.is_empty()), "{format:?}");
        }
    }
}

#[test]
fn hostile_xml_and_archives_are_contained() {
    let document = |xml: &str| segments(Format::Docx, package(&[("word/document.xml", xml)]));
    let external = r#"<!DOCTYPE d [<!ENTITY x SYSTEM "file:///C:/Windows/win.ini">]>"#;
    assert!(document(&format!("{external}{}", word(&p("&x;")))).is_err());

    let deep = 200_000;
    let nested = word(&format!("{}{}{}", "<w:sdt>".repeat(deep), p("x"), "</w:sdt>".repeat(deep)));
    let worker = std::thread::Builder::new().stack_size(64 * 1024 * 1024);
    let result = worker.spawn(move || segments(Format::Docx, package(&[("word/document.xml", &nested)])).unwrap_or_default());
    assert!(result.unwrap().join().unwrap().is_empty());

    let mut zip = zip::ZipWriter::new(Cursor::new(Vec::new()));
    zip.start_file("xl/workbook.xml", SimpleFileOptions::default()).unwrap();
    for _ in 0..257 {
        zip.write_all(&vec![b' '; 1024 * 1024]).unwrap();
    }
    let bomb = zip.finish().unwrap().into_inner();
    assert!(segments(Format::Xlsx, bomb).unwrap_err().to_string().contains("too large"));
}
