//! Text extraction: file bytes -> located [`Segment`]s.
//!
//! Input is untrusted. Archives are bounded by the bytes actually inflated, XML
//! is parsed without DTDs or external entities, and callers run this inside
//! `catch_unwind` on a large stack (see `engine`).
use anyhow::{Context, Result, bail};
use calamine::{Data, Reader, SheetType};
use chrono::Timelike;
use roxmltree::Node;
use std::io::{Cursor, Read};
use std::ops::ControlFlow;
use std::path::Path;

/// Bump when the output changes for the same file, so cached text is rebuilt.
pub const VERSION: u32 = 1;
/// Most bytes inflated from one Office file.
const MAX_INFLATED: u64 = 256 * 1024 * 1024;
/// XML nested deeper than this is not a real document.
const MAX_DEPTH: usize = 256;

#[derive(Clone, Debug, PartialEq)]
pub struct Segment {
    pub text: String,
    /// Where in the document, e.g. `page 3` or `sheet 'Data' cell B12`.
    pub location: String,
    /// Table row this came from, unique within the file.
    pub row: Option<u32>,
    /// True for a whole row joined with ` | `, repeating its cells.
    pub joined_row: bool,
}

impl Segment {
    pub fn new(text: impl Into<String>, location: impl Into<String>) -> Self {
        Self { text: text.into(), location: location.into(), row: None, joined_row: false }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Text,
    Pdf,
    Docx,
    Xlsx,
    Xls,
    Pptx,
    Doc,
    Ppt,
}

impl Format {
    pub fn of(name: &str) -> Option<Self> {
        Some(match Path::new(name).extension()?.to_str()?.to_ascii_lowercase().as_str() {
            "txt" | "md" | "csv" | "log" | "json" | "xml" | "py" => Self::Text,
            "pdf" => Self::Pdf,
            "docx" | "docm" | "dotx" | "dotm" => Self::Docx,
            "xlsx" | "xlsm" | "xltx" | "xltm" => Self::Xlsx,
            "xls" => Self::Xls,
            "pptx" | "pptm" | "ppsx" | "potx" => Self::Pptx,
            "doc" => Self::Doc,
            "ppt" => Self::Ppt,
            _ => return None,
        })
    }

    pub fn is_zipped(self) -> bool {
        matches!(self, Self::Docx | Self::Xlsx | Self::Pptx)
    }
}

/// Receives segments; returns `Break` when it needs no more.
pub type Sink<'a> = &'a mut dyn FnMut(Segment) -> ControlFlow<()>;

/// Feed every segment of `data` to `sink`. Segments delivered before an error
/// are valid.
pub fn extract(format: Format, data: Vec<u8>, sink: Sink) -> Result<()> {
    let mut out = Out { sink, row: 0, stopped: false };
    match format {
        Format::Text => text(&data, &mut out),
        Format::Pdf => pdf(data, &mut out)?,
        Format::Docx => docx(data, &mut out)?,
        Format::Pptx => pptx(data, &mut out)?,
        Format::Xlsx => xlsx(data, &mut out)?,
        Format::Xls => xls(data, &mut out)?,
        Format::Doc => ole(data, "WordDocument", "document body", &mut out)?,
        Format::Ppt => ole(data, "PowerPoint Document", "slide text", &mut out)?,
    }
    Ok(())
}

struct Out<'a> {
    sink: Sink<'a>,
    row: u32,
    stopped: bool,
}

impl Out<'_> {
    fn send(&mut self, segment: Segment) {
        if !self.stopped && !segment.text.trim().is_empty() {
            self.stopped = (self.sink)(segment).is_break();
        }
    }

    /// Emit a table row: each `(text, location)` cell, then the joined row.
    fn row(&mut self, cells: Vec<(String, String)>, row_location: String) {
        self.row += 1;
        let row = Some(self.row);
        let cells: Vec<_> = cells.into_iter().filter(|(text, _)| !text.trim().is_empty()).collect();
        let joined = (cells.len() > 1).then(|| cells.iter().map(|(t, _)| t.trim()).collect::<Vec<_>>().join(" | "));
        for (text, location) in cells {
            self.send(Segment { text: text.trim().to_owned(), location, row, joined_row: false });
        }
        if let Some(text) = joined {
            self.send(Segment { text, location: row_location, row, joined_row: true });
        }
    }
}

// --- Plain text ---------------------------------------------------------------

fn text(data: &[u8], out: &mut Out) {
    // UTF-16 needs its byte-order mark; anything that is not UTF-8 is read as
    // Windows-1252, the usual encoding of older Windows text files.
    let text = match encoding_rs::Encoding::for_bom(data) {
        Some((encoding, _)) => encoding.decode(data).0,
        None => match std::str::from_utf8(data) {
            Ok(text) => text.into(),
            Err(_) => encoding_rs::WINDOWS_1252.decode(data).0,
        },
    };
    for (i, line) in text.replace("\r\n", "\n").split(['\n', '\r']).enumerate() {
        out.send(Segment::new(line, format!("line {}", i + 1)));
        if out.stopped {
            return;
        }
    }
}

// --- PDF ----------------------------------------------------------------------

fn pdf(data: Vec<u8>, out: &mut Out) -> Result<()> {
    let document = pdf_oxide::document::PdfDocument::from_bytes(data)?;
    let mut failed = None;
    for page in 0..document.page_count()? {
        match document.extract_text(page) {
            Ok(text) => out.send(Segment::new(text, format!("page {}", page + 1))),
            Err(error) => failed = Some(error),
        }
        if out.stopped {
            return Ok(());
        }
    }
    failed.map_or(Ok(()), |error| Err(error.into()))
}

// --- Word and PowerPoint --------------------------------------------------------

struct Package {
    zip: zip::ZipArchive<Cursor<Vec<u8>>>,
    budget: u64,
}

impl Package {
    fn open(data: Vec<u8>) -> Result<Self> {
        Ok(Self { zip: zip::ZipArchive::new(Cursor::new(data))?, budget: MAX_INFLATED })
    }

    fn read(&mut self, name: &str) -> Result<String> {
        let mut bytes = Vec::new();
        // The header's size is not trusted: count what is really inflated.
        self.zip.by_name(name)?.take(self.budget + 1).read_to_end(&mut bytes)?;
        self.budget = self.budget.checked_sub(bytes.len() as u64).context("document is too large when unpacked")?;
        Ok(String::from_utf8(bytes)?)
    }

    /// `(id, type, target part)` for each internal relationship of `part`.
    fn relationships(&mut self, part: &str) -> Result<Vec<(String, String, String)>> {
        let (dir, file) = part.rsplit_once('/').unwrap_or(("", part));
        let xml = self.read(&format!("{dir}/_rels/{file}.rels"))?;
        let document = roxmltree::Document::parse(&xml)?;
        let internal = document.root_element().children().filter(|r| r.is_element() && r.attribute("TargetMode") != Some("External"));
        Ok(internal
            .map(|r| {
                let get = |name| r.attribute(name).unwrap_or_default().to_owned();
                (get("Id"), get("Type"), resolve(dir, &get("Target")))
            })
            .collect())
    }
}

/// Resolve a relationship target against the folder of the part that owns it.
fn resolve(dir: &str, target: &str) -> String {
    if let Some(absolute) = target.strip_prefix('/') {
        return absolute.to_owned();
    }
    let mut parts: Vec<&str> = dir.split('/').collect();
    for step in target.split('/') {
        match step {
            ".." => { parts.pop(); }
            "." | "" => {}
            step => parts.push(step),
        }
    }
    parts.join("/")
}

/// Elements whose text is a duplicate, deleted, or formatting only.
fn is_ignored(node: Node) -> bool {
    matches!(node.tag_name().name(), "Fallback" | "del" | "moveFrom" | "pPr" | "rPr")
}

/// Text directly in a paragraph, excluding any text box anchored to it.
fn paragraph_text(node: Node, depth: usize, text: &mut String) {
    if depth > MAX_DEPTH {
        return;
    }
    for child in node.children().filter(|c| c.is_element() && !is_ignored(*c)) {
        match child.tag_name().name() {
            "t" => text.extend(child.children().filter_map(|c| c.text())),
            "tab" | "ptab" => text.push('\t'),
            "br" | "cr" => text.push('\n'),
            "noBreakHyphen" => text.push('-'),
            "txbxContent" => {}
            _ => paragraph_text(child, depth + 1, text),
        }
    }
}

/// Every paragraph below `node`, one per line, including nested ones.
fn all_paragraphs(node: Node, depth: usize, text: &mut String) {
    if depth > MAX_DEPTH {
        return;
    }
    for child in node.children().filter(|c| c.is_element() && !is_ignored(*c)) {
        if child.tag_name().name() == "p" {
            if !text.is_empty() {
                text.push('\n');
            }
            paragraph_text(child, depth + 1, text);
        }
        all_paragraphs(child, depth + 1, text);
    }
}

/// Children called `name`, looking through content controls and tracked insertions.
fn children_named<'a, 'i>(node: Node<'a, 'i>, name: &str, depth: usize, found: &mut Vec<Node<'a, 'i>>) {
    for child in node.children() {
        match child.tag_name().name() {
            tag if tag == name => found.push(child),
            "sdt" | "sdtContent" | "ins" | "customXml" | "smartTag" if depth < MAX_DEPTH => {
                children_named(child, name, depth + 1, found);
            }
            _ => {}
        }
    }
}

fn table(node: Node, cell_location: &dyn Fn(usize, usize) -> String, row_location: &dyn Fn(usize) -> String, out: &mut Out) {
    let mut rows = Vec::new();
    children_named(node, "tr", 0, &mut rows);
    for (r, row) in rows.into_iter().enumerate() {
        let number = |parent: Node, group: &str, name: &str| -> Option<usize> {
            let property = parent.children().find(|c| c.has_tag_name_local(group))?.children().find(|c| c.has_tag_name_local(name))?;
            property.attributes().find(|a| a.name() == "val")?.value().parse().ok()
        };
        let mut column = 1 + number(row, "trPr", "gridBefore").unwrap_or(0);
        let mut nodes = Vec::new();
        children_named(row, "tc", 0, &mut nodes);
        let mut cells = Vec::new();
        for cell in nodes {
            let mut text = String::new();
            all_paragraphs(cell, 0, &mut text);
            cells.push((text, cell_location(r + 1, column)));
            column = column.saturating_add(number(cell, "tcPr", "gridSpan").unwrap_or(1));
        }
        out.row(cells, row_location(r + 1));
    }
}

trait LocalName {
    fn has_tag_name_local(&self, name: &str) -> bool;
}

impl LocalName for Node<'_, '_> {
    fn has_tag_name_local(&self, name: &str) -> bool {
        self.tag_name().name() == name
    }
}

struct WordPart {
    /// Prefix for locations outside the main text, e.g. `header `.
    label: &'static str,
    paragraphs: usize,
    tables: usize,
}

fn word_blocks(node: Node, depth: usize, part: &mut WordPart, out: &mut Out) {
    if depth > MAX_DEPTH || out.stopped {
        return;
    }
    let label = part.label;
    for child in node.children().filter(|c| c.is_element() && !is_ignored(*c)) {
        match child.tag_name().name() {
            "p" => {
                part.paragraphs += 1;
                let mut text = String::new();
                paragraph_text(child, 0, &mut text);
                out.send(Segment::new(text, format!("{label}paragraph {}", part.paragraphs)));
                word_blocks(child, depth + 1, part, out); // text boxes
            }
            "tbl" => {
                part.tables += 1;
                let t = part.tables;
                table(child, &|r, c| format!("{label}table {t} row {r} col {c}"), &|r| format!("{label}table {t} row {r}"), out);
            }
            _ => word_blocks(child, depth + 1, part, out),
        }
    }
}

fn docx(data: Vec<u8>, out: &mut Out) -> Result<()> {
    let mut package = Package::open(data)?;
    const MAIN: &str = "word/document.xml";
    let mut parts = vec![(MAIN.to_owned(), "")];
    for (_, kind, target) in package.relationships(MAIN).unwrap_or_default() {
        match kind.rsplit('/').next() {
            Some("header") => parts.push((target, "header ")),
            Some("footer") => parts.push((target, "footer ")),
            Some("footnotes") => parts.push((target, "footnote ")),
            Some("endnotes") => parts.push((target, "endnote ")),
            Some("comments") => parts.push((target, "comment ")),
            _ => {}
        }
    }
    for (name, label) in parts {
        let xml = package.read(&name)?;
        let document = roxmltree::Document::parse(&xml)?;
        word_blocks(document.root_element(), 0, &mut WordPart { label, paragraphs: 0, tables: 0 }, out);
        if out.stopped {
            break;
        }
    }
    Ok(())
}

fn slide_shapes(node: Node, depth: usize, location: &str, out: &mut Out) {
    if depth > MAX_DEPTH || out.stopped {
        return;
    }
    for child in node.children().filter(|c| c.is_element() && !is_ignored(*c)) {
        match child.tag_name().name() {
            "txBody" => {
                let mut text = String::new();
                all_paragraphs(child, 0, &mut text);
                out.send(Segment::new(text, location));
            }
            "tbl" => table(child, &|_, _| location.to_owned(), &|r| format!("{location} table row {r}"), out),
            _ => slide_shapes(child, depth + 1, location, out),
        }
    }
}

fn pptx(data: Vec<u8>, out: &mut Out) -> Result<()> {
    let mut package = Package::open(data)?;
    const MAIN: &str = "ppt/presentation.xml";
    let targets = package.relationships(MAIN)?;
    let xml = package.read(MAIN)?;
    let presentation = roxmltree::Document::parse(&xml)?;
    let ids = presentation.descendants().filter(|n| n.has_tag_name_local("sldId"));
    let ids = ids.filter_map(|n| n.attributes().find(|a| a.name() == "id" && a.namespace().is_some()));
    let slides: Vec<String> = ids.filter_map(|id| targets.iter().find(|t| t.0 == id.value())).map(|t| t.2.clone()).collect();

    for (i, slide) in slides.iter().enumerate() {
        let location = format!("slide {}", i + 1);
        let xml = package.read(slide)?;
        slide_shapes(roxmltree::Document::parse(&xml)?.root_element(), 0, &location, out);
        let notes = package.relationships(slide).unwrap_or_default().into_iter().find(|r| r.1.ends_with("/notesSlide"));
        if let Some((_, _, part)) = notes {
            let xml = package.read(&part)?;
            slide_shapes(roxmltree::Document::parse(&xml)?.root_element(), 0, &format!("{location} notes"), out);
        }
        if out.stopped {
            break;
        }
    }
    Ok(())
}

// --- Excel ----------------------------------------------------------------------

fn cell_text(value: &Data) -> String {
    match value {
        Data::Bool(value) => if *value { "TRUE" } else { "FALSE" }.into(),
        Data::DateTime(value) => {
            let Some(date) = value.as_datetime() else { return value.as_f64().to_string() };
            if value.is_duration() || value.as_f64() < 1.0 {
                date.format("%H:%M:%S").to_string()
            } else if date.num_seconds_from_midnight() == 0 {
                date.format("%Y-%m-%d").to_string()
            } else {
                date.format("%Y-%m-%d %H:%M:%S").to_string()
            }
        }
        value => value.to_string(),
    }
}

fn column_name(mut column: u32) -> String {
    let mut name = String::new();
    loop {
        name.insert(0, (b'A' + (column % 26) as u8) as char);
        if column < 26 {
            return name;
        }
        column = column / 26 - 1;
    }
}

/// Groups cells (0-based row and column, in row order) into table rows.
struct SheetRows<'s> {
    sheet: &'s str,
    row: u32,
    cells: Vec<(String, String)>,
}

impl SheetRows<'_> {
    fn add(&mut self, (row, column): (u32, u32), value: &Data, out: &mut Out) {
        if row != self.row {
            self.flush(out);
            self.row = row;
        }
        let text = cell_text(value);
        if !text.trim().is_empty() {
            self.cells.push((text, format!("sheet '{}' cell {}{}", self.sheet, column_name(column), row + 1)));
        }
    }

    fn flush(&mut self, out: &mut Out) {
        let cells = std::mem::take(&mut self.cells);
        out.row(cells, format!("sheet '{}' row {}", self.sheet, self.row + 1));
    }
}

fn worksheets(sheets: &[calamine::Sheet]) -> Vec<String> {
    sheets.iter().filter(|s| s.typ == SheetType::WorkSheet).map(|s| s.name.clone()).collect()
}

fn xlsx(data: Vec<u8>, out: &mut Out) -> Result<()> {
    // calamine does not limit how far a part inflates, so measure first.
    let mut package = Package::open(data)?;
    let mut total = 0;
    for i in 0..package.zip.len() {
        total += std::io::copy(&mut package.zip.by_index(i)?.take(MAX_INFLATED + 1 - total), &mut std::io::sink())?;
        if total > MAX_INFLATED {
            bail!("workbook is too large when unpacked");
        }
    }
    let mut book = calamine::Xlsx::new(package.zip.into_inner())?;
    for name in worksheets(book.sheets_metadata()) {
        let mut rows = SheetRows { sheet: &name, row: 0, cells: Vec::new() };
        // Streamed: a dense range would allocate every cell up to a stray far corner.
        let mut cells = book.worksheet_cells_reader(&name)?;
        while let Some(cell) = cells.next_cell()? {
            rows.add(cell.get_position(), &Data::from(cell.get_value().clone()), out);
            if out.stopped {
                return Ok(());
            }
        }
        rows.flush(out);
    }
    Ok(())
}

fn xls(data: Vec<u8>, out: &mut Out) -> Result<()> {
    let mut book = calamine::Xls::new(Cursor::new(data))?;
    for name in worksheets(book.sheets_metadata()) {
        let range = book.worksheet_range(&name)?;
        let (top, left) = range.start().unwrap_or_default();
        let mut rows = SheetRows { sheet: &name, row: 0, cells: Vec::new() };
        for (row, column, value) in range.used_cells() {
            rows.add((top + row as u32, left + column as u32), value, out);
            if out.stopped {
                return Ok(());
            }
        }
        rows.flush(out);
    }
    Ok(())
}

// --- Legacy .doc and .ppt ---------------------------------------------------------

/// Best effort: readable ASCII runs, stored as UTF-16LE or 8-bit, from one stream.
fn ole(data: Vec<u8>, stream: &str, location: &str, out: &mut Out) -> Result<()> {
    let mut raw = Vec::new();
    cfb::CompoundFile::open(Cursor::new(data))?.open_stream(stream)?.read_to_end(&mut raw)?;
    out.send(Segment::new(readable_runs(&raw), location));
    Ok(())
}

fn readable_runs(raw: &[u8]) -> String {
    let runs = |pattern| -> Vec<String> {
        let re = regex::bytes::Regex::new(pattern).unwrap();
        re.find_iter(raw).map(|m| m.as_bytes().iter().filter(|b| **b != 0).map(|b| *b as char).collect()).collect()
    };
    let mut parts = runs(r"(?-u)(?:[\x20-\x7e\t]\x00){4,}");
    parts.extend(runs(r"(?-u)[\x20-\x7e\t]{4,}"));
    parts.join(" ")
}

#[cfg(test)]
mod tests;
