//! Writes results to CSV or Excel. Text comes from untrusted files, so nothing
//! may turn into a live formula: CSV values are escaped, and Excel cells are
//! written as typed strings, which are never evaluated.
use crate::engine::{Counts, Gap, cut_notes};
use crate::rank::Match;
use anyhow::{Context, Result, bail};
use rust_xlsxwriter::{Format, FormatAlign, FormatUnderline, Url, Workbook};
use std::io::Write;
use std::path::Path;

const HEADERS: [&str; 11] = [
    "Rank", "Filename", "Path", "Match Type", "Score", "Snippet", "Location", "Modified", "Size (KB)", "Query", "Evidence",
];
const PATH_COLUMN: u16 = 2;
/// Excel's limit on characters in a cell.
const MAX_CELL: usize = 32_767;

/// Check the file type before a long search rather than after it.
pub fn check_type(path: &Path) -> Result<bool> {
    match path.extension().unwrap_or_default().to_string_lossy().to_lowercase().as_str() {
        "csv" => Ok(false),
        "xlsx" => Ok(true),
        _ => bail!("Unsupported file type for {} (use .csv or .xlsx).", path.display()),
    }
}

/// Write `results` to `path`; the extension picks the format. Excel files also
/// list `gaps`, what was not searched, on a second sheet, which says so if
/// `counts` shows there were more than are listed.
pub fn export(results: &[Match], gaps: &[Gap], counts: &Counts, path: &Path) -> Result<()> {
    let excel = check_type(path)?;
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let written = if excel { to_excel(results, gaps, counts, path) } else { to_csv(results, path) };
    written.with_context(|| format!("Could not write {}. Is it open in another program?", path.display()))
}

enum Cell {
    Number(f64),
    Text(String),
}

fn row(rank: usize, m: &Match) -> [Cell; 11] {
    use Cell::{Number, Text};
    let round = |n: f64| (n * 10.0).round() / 10.0;
    [
        Number(rank as f64),
        Text(m.file_name()),
        Text(m.path.display().to_string()),
        Text(m.kind.label().into()),
        Number(round(m.score)),
        Text(m.snippet.clone()),
        Text(m.location.clone()),
        Text(m.modified_text()),
        Number(round(m.size as f64 / 1024.0)),
        Text(m.query.clone()),
        Text(m.evidence.join(" | ")),
    ]
}

/// Prefix `'` where a spreadsheet would read the value as a formula.
fn escape_formula(text: String) -> String {
    if text.starts_with(['=', '+', '-', '@', '\t', '\r', '\n']) { format!("'{text}") } else { text }
}

fn to_csv(results: &[Match], path: &Path) -> Result<()> {
    let mut file = std::fs::File::create(path)?;
    file.write_all("\u{FEFF}".as_bytes())?; // tells Excel the file is UTF-8
    let mut csv = csv::WriterBuilder::new().terminator(csv::Terminator::CRLF).from_writer(file);
    csv.write_record(HEADERS)?;
    for (i, m) in results.iter().enumerate() {
        csv.write_record(row(i + 1, m).map(|cell| match cell {
            Cell::Number(n) => n.to_string(),
            Cell::Text(text) => escape_formula(text),
        }))?;
    }
    csv.flush()?;
    Ok(())
}

fn capped(text: &str) -> String {
    text.chars().take(MAX_CELL).collect()
}

fn to_excel(results: &[Match], gaps: &[Gap], counts: &Counts, path: &Path) -> Result<()> {
    let mut book = Workbook::new();
    let header = Format::new()
        .set_bold()
        .set_font_color("FFFFFF")
        .set_background_color("305496")
        .set_align(FormatAlign::VerticalCenter);
    let link = Format::new().set_font_color("0563C1").set_underline(FormatUnderline::Single);
    let sheet = book.add_worksheet();
    sheet.set_name("Results")?;
    for (column, title) in (0..).zip(HEADERS) {
        sheet.write_string_with_format(0, column, title, &header)?;
    }
    for (r, m) in (1..).zip(results) {
        for (column, cell) in (0..).zip(row(r as usize, m)) {
            match cell {
                Cell::Number(n) => sheet.write_number(r, column, n)?,
                Cell::Text(text) if column == PATH_COLUMN => {
                    let url = Url::new(format!("file:///{text}")).set_text(&text);
                    // Excel limits the length and number of links; keep the text regardless.
                    match sheet.write_url_with_format(r, column, url, &link) {
                        Ok(sheet) => sheet,
                        Err(_) => sheet.write_string(r, column, &text)?,
                    }
                }
                Cell::Text(text) => sheet.write_string(r, column, capped(&text))?,
            };
        }
    }
    sheet.set_freeze_panes(1, 0)?;
    sheet.autofilter(0, 0, results.len() as u32, HEADERS.len() as u16 - 1)?;
    sheet.set_autofit_max_width(500);
    sheet.autofit();
    if !gaps.is_empty() {
        let sheet = book.add_worksheet();
        sheet.set_name("Not searched")?;
        // Notes on a cut list go above the header, where filtering cannot move them.
        let notes: Vec<String> = cut_notes(counts, gaps).collect();
        let top = notes.len() as u32;
        for (column, title) in (0..).zip(["Reason type", "Path", "Details"]) {
            sheet.write_string_with_format(top, column, title, &header)?;
        }
        for (r, gap) in (top + 1..).zip(gaps) {
            sheet.write_string(r, 0, gap.kind.label())?;
            sheet.write_string(r, 1, capped(&gap.path.display().to_string()))?;
            sheet.write_string(r, 2, capped(&gap.reason))?;
        }
        sheet.set_freeze_panes(top + 1, 0)?;
        sheet.autofilter(top, 0, top + gaps.len() as u32, 2)?;
        sheet.set_autofit_max_width(500);
        sheet.autofit();
        // Written after the fit, so a note does not widen the first column.
        for (r, note) in (0..).zip(notes) {
            sheet.write_string(r, 0, note)?;
        }
    }
    book.save(path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::GapKind;
    use crate::matching::Kind;
    use calamine::{Data, Reader};
    use chrono::Local;

    fn result(snippet: &str) -> Match {
        Match {
            path: r"C:\docs\50% #2 pump.txt".into(),
            kind: Kind::Content,
            score: 10.0,
            snippet: snippet.into(),
            location: "line 1".into(),
            modified: Local::now(),
            size: 2048,
            query: "pump".into(),
            evidence: vec!["one".into(), "x".repeat(40_000)],
        }
    }

    #[test]
    fn csv_is_utf8_and_formulas_are_escaped() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("new folder/r.CSV");
        export(&[result("=cmd|' /c calc'!A1"), result("…ß, \"q\"")], &[], &Counts::default(), &path).unwrap();
        let text = std::fs::read_to_string(&path).unwrap();
        assert!(text.starts_with("\u{FEFF}Rank,Filename,Path,"));
        let rows: Vec<_> = csv::Reader::from_reader(text.as_bytes()).into_records().map(Result::unwrap).collect();
        assert_eq!(&rows[0][5], "'=cmd|' /c calc'!A1");
        assert_eq!((&rows[1][5], &rows[1][8]), ("…ß, \"q\"", "2"));
    }

    #[test]
    fn excel_keeps_formulas_as_text() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("r.xlsx");
        export(&[result("=1+1")], &[], &Counts::default(), &path).unwrap();
        let mut book: calamine::Xlsx<_> = calamine::open_workbook(&path).unwrap();
        assert_eq!(book.sheet_names(), ["Results"], "no second sheet without gaps");
        let sheet = book.worksheet_range("Results").unwrap();
        assert_eq!(sheet.get_value((1, 5)), Some(&Data::String("=1+1".into())));
        assert_eq!(sheet.get_value((1, 2)), Some(&Data::String(r"C:\docs\50% #2 pump.txt".into())));
        assert!(book.worksheet_formula("Results").unwrap().is_empty());
    }

    #[test]
    fn excel_lists_what_was_not_searched() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("r.xlsx");
        let gap = Gap { kind: GapKind::Unreadable, path: "=1+1.pdf".into(), reason: "x".repeat(40_000) };
        let counts = Counts { failed: 3214, ..Default::default() };
        export(&[result("a")], &[gap], &counts, &path).unwrap();
        let mut book: calamine::Xlsx<_> = calamine::open_workbook(&path).unwrap();
        assert_eq!(book.sheet_names(), ["Results", "Not searched"]);
        let sheet = book.worksheet_range("Not searched").unwrap();
        let row = |r| (0..3).map(|c| sheet.get_value((r, c)).unwrap().to_string()).collect::<Vec<_>>();
        assert_eq!(row(0), ["Files that could not be read: the first 1 of 3,214 are listed.", "", ""]);
        assert_eq!(row(1), ["Reason type", "Path", "Details"]);
        assert_eq!(row(2), ["Files that could not be read", "=1+1.pdf", &"x".repeat(MAX_CELL)]);
        assert!(book.worksheet_formula("Not searched").unwrap().is_empty());
        let filtered = ("_xlnm._FilterDatabase".to_owned(), "'Not searched'!$A$2:$C$3".to_owned());
        assert!(book.defined_names().contains(&filtered), "{:?}", book.defined_names());
    }

    #[test]
    fn other_types_are_refused() {
        assert!(export(&[], &[], &Counts::default(), Path::new("results.pdf")).is_err());
        assert!(export(&[], &[], &Counts::default(), Path::new("results")).is_err());
    }
}
