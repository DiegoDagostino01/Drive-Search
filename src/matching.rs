//! Matching a query against file names, folder names and extracted text.
use crate::extract::Segment;
use crate::query::{Needle, Query, compact, fold};
use std::ops::{ControlFlow, Range};
use std::path::{Component, Path};

const SCORE_NAME_EXACT: f64 = 100.0;
const SCORE_NAME: f64 = 50.0;
const SCORE_FOLDER: f64 = 25.0;
pub const SCORE_CONTENT: f64 = 10.0;
/// Text hits kept per search word per file: enough to reach the content score cap.
const MAX_HITS_PER_NEEDLE: usize = 5;
/// Characters of context on each side of a text hit.
const SNIPPET_RADIUS: usize = 100;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Name,
    Folder,
    Content,
}

impl Kind {
    pub fn label(self) -> &'static str {
        match self {
            Self::Name => "filename",
            Self::Folder => "folder",
            Self::Content => "content",
        }
    }
}

/// One reason a file is relevant to one search word.
#[derive(Clone, Debug)]
pub struct Hit {
    pub kind: Kind,
    /// Index into the query's needles.
    pub needle: usize,
    pub score: f64,
    pub snippet: String,
    pub location: String,
}

/// Hits for one file, grouped by query.
pub type Hits = Vec<Vec<Hit>>;

#[derive(Debug, Default)]
struct FolderMatch {
    /// Nearest folder whose name contains the needle.
    full: Option<String>,
    /// Longest qualifying leading part found in a folder name.
    partial: Option<String>,
}

/// What one directory's path contributes to every file in it. Worked out once
/// per directory rather than once per file.
#[derive(Debug)]
pub struct FolderMatches(Vec<Vec<FolderMatch>>);

impl FolderMatches {
    pub fn new(dir: &Path, queries: &[Query]) -> Self {
        // Each folder name is tested on its own, so a part number can never be
        // pieced together from two neighbouring folder names.
        let folders: Vec<String> = dir
            .components()
            .rev()
            .filter_map(|c| match c {
                Component::Normal(name) => Some(name.to_string_lossy().into_owned()),
                _ => None,
            })
            .collect();
        let of = |needle: &Needle| {
            let full = folders.iter().find(|f| needle.name.is_match(f)).cloned();
            let partial = if full.is_none() {
                folders.iter().filter_map(|f| partial(needle, f)).max_by_key(|p| p.len())
            } else {
                None
            };
            FolderMatch { full, partial: partial.map(str::to_owned) }
        };
        Self(queries.iter().map(|q| q.needles.iter().map(of).collect()).collect())
    }
}

fn partial<'n>(needle: &'n Needle, name: &str) -> Option<&'n str> {
    let shortest = &needle.prefixes.last()?.0;
    let name = fold(name, needle.case_sensitive);
    if !name.contains(shortest.as_str()) {
        return None;
    }
    needle.prefixes.iter().find(|(folded, _)| name.contains(folded.as_str())).map(|(_, typed)| typed.as_str())
}

fn is_exact(needle: &Needle, stem: &str) -> bool {
    let cs = needle.case_sensitive;
    fold(stem, cs) == fold(&needle.text, cs) || needle.compact.as_ref().is_some_and(|c| *c == compact(stem, cs))
}

fn name_hit(needle: &Needle, folder: &FolderMatch, dir: &Path, name: &str) -> Option<(Kind, f64, String)> {
    if needle.name.is_match(name) {
        let stem = Path::new(name).file_stem().unwrap_or_default().to_string_lossy();
        let score = if is_exact(needle, &stem) { SCORE_NAME_EXACT } else { SCORE_NAME };
        return Some((Kind::Name, score, "filename".into()));
    }
    if let Some(folder) = &folder.full {
        return Some((Kind::Folder, SCORE_FOLDER, folder.clone()));
    }
    if needle.text.contains(['\\', '/']) && needle.name.is_match(&dir.join(name).to_string_lossy()) {
        return Some((Kind::Folder, SCORE_FOLDER, "path".into()));
    }
    let share = |part: &str| part.chars().count() as f64 / needle.text.chars().count() as f64;
    if let Some(part) = partial(needle, name) {
        return Some((Kind::Name, SCORE_NAME * share(part), format!("name ~ {part}")));
    }
    let part = folder.partial.as_deref()?;
    Some((Kind::Folder, SCORE_FOLDER * share(part), format!("folder ~ {part}")))
}

pub fn match_name(queries: &[Query], folders: &FolderMatches, dir: &Path, name: &str) -> Hits {
    let per_query = queries.iter().zip(&folders.0).map(|(query, folders)| {
        let hits = query.needles.iter().zip(folders).enumerate();
        hits.filter_map(|(i, (needle, folder))| {
            let (kind, score, location) = name_hit(needle, folder, dir, name)?;
            Some(Hit { kind, needle: i, score, snippet: name.to_owned(), location })
        })
        .collect()
    });
    per_query.collect()
}

/// Collects text hits from the segments of one file.
pub struct ContentMatcher<'q> {
    queries: &'q [Query],
    pub hits: Hits,
    /// Per query and needle: hits so far, and the last table row that had one.
    seen: Vec<Vec<(usize, Option<u32>)>>,
}

impl<'q> ContentMatcher<'q> {
    pub fn new(queries: &'q [Query]) -> Self {
        Self {
            queries,
            hits: vec![Vec::new(); queries.len()],
            seen: queries.iter().map(|q| vec![(0, None); q.needles.len()]).collect(),
        }
    }

    /// Match one segment; `Break` once no search word needs more hits.
    pub fn add(&mut self, segment: &Segment) -> ControlFlow<()> {
        let mut all_full = true;
        for ((query, hits), seen) in self.queries.iter().zip(&mut self.hits).zip(&mut self.seen) {
            for (i, (needle, (count, last_row))) in query.needles.iter().zip(seen).enumerate() {
                // A joined table row repeats its cells: only count what no cell matched.
                let repeat = segment.joined_row && last_row.is_some() && *last_row == segment.row;
                let mut from = 0;
                while *count < MAX_HITS_PER_NEEDLE && !repeat {
                    let Some(range) = needle.content.find_at(&segment.text, from) else { break };
                    from = range.end;
                    *count += 1;
                    *last_row = segment.row;
                    hits.push(Hit {
                        kind: Kind::Content,
                        needle: i,
                        score: SCORE_CONTENT,
                        snippet: snippet(&segment.text, range),
                        location: segment.location.clone(),
                    });
                }
                all_full &= *count >= MAX_HITS_PER_NEEDLE;
            }
        }
        if all_full { ControlFlow::Break(()) } else { ControlFlow::Continue(()) }
    }
}

/// The match with some context, on one line and without control characters
/// (they would corrupt a console or make an Excel export invalid).
fn snippet(text: &str, range: Range<usize>) -> String {
    let start = text[..range.start].char_indices().rev().nth(SNIPPET_RADIUS - 1).map_or(0, |(i, _)| i);
    let end = text[range.end..].char_indices().nth(SNIPPET_RADIUS).map_or(text.len(), |(i, _)| range.end + i);
    let clean: String = text[start..end].chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    let words: Vec<&str> = clean.split_whitespace().collect();
    let before = if start > 0 { "…" } else { "" };
    let after = if end < text.len() { "…" } else { "" };
    format!("{before}{}{after}", words.join(" "))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::query::{Strictness, parse_queries};

    fn hit_at(path: &str, raw: &str, strictness: Strictness) -> Option<(Kind, f64, String)> {
        let queries = parse_queries(raw, false, strictness).unwrap();
        let path = Path::new(path);
        let dir = path.parent().unwrap();
        let hits = match_name(&queries, &FolderMatches::new(dir, &queries), dir, path.file_name().unwrap().to_str().unwrap());
        hits[0].first().map(|h| (h.kind, h.score, h.location.clone()))
    }

    fn hit(path: &str, raw: &str) -> Option<(Kind, f64, String)> {
        hit_at(path, raw, Strictness::Balanced)
    }

    #[test]
    fn exact_partial_and_missing_names() {
        assert_eq!(hit(r"C:\d\REPRIME.txt", "reprime"), Some((Kind::Name, 100.0, "filename".into())));
        assert_eq!(hit(r"C:\d\reprime_log.txt", "reprime"), Some((Kind::Name, 50.0, "filename".into())));
        assert_eq!(hit(r"C:\d\other.txt", "reprime"), None);
        assert_eq!(hit(r"C:\d\deliverypressure.pdf", "\"delivery pressure\""), None);
    }

    #[test]
    fn part_numbers_ignore_separators_in_names() {
        assert_eq!(hit(r"C:\d\558 2 30196.txt", "558-2-30196").unwrap().1, 100.0);
        for query in ["558_2_30196", "558230196"] {
            assert!(hit(r"C:\d\558-2-30196.pdf", query).is_some());
        }
        assert!(hit("C:\\d\\558\u{2013}2\u{2013}30196 drawing.pdf", "558-2-30196").is_some());
        assert!(hit(r"C:\d\ID-284-TH1 report.pdf", "ID284TH1").is_some());
        assert_eq!(hit(r"C:\d\558-2-30196.pdf", "5582030196"), None);
    }

    #[test]
    fn folder_names_match_at_a_lower_score() {
        let found = hit(r"C:\39-0097-5010 - QTR\Issue C\Report.pdf", "39-0097-5010");
        assert_eq!(found, Some((Kind::Folder, 25.0, "39-0097-5010 - QTR".into())));
        assert_eq!(hit(r"C:\39-0097-5010\39-0097-5010 a.pdf", "39-0097-5010").unwrap().0, Kind::Name);
        assert_eq!(hit(r"C:\Rev 2\558 pumps\a.pdf", "2558"), None, "digits from two folders must not combine");
        assert_eq!(hit(r"C:\787\Reports\a.pdf", r"787\Reports").unwrap().2, "path");
    }

    #[test]
    fn leading_part_of_a_part_number() {
        let (kind, score, location) = hit(r"C:\d\ID285TH1.txt", "ID285TH12").unwrap();
        assert_eq!((kind, location.as_str()), (Kind::Name, "name ~ ID285TH1"));
        assert!((score - 50.0 * 8.0 / 9.0).abs() < 1e-9);
        assert_eq!(hit(r"C:\ID285TH1\report.pdf", "ID285TH12").unwrap().2, "folder ~ ID285TH1");
        assert_eq!(hit(r"C:\d\ABC.txt", "ABCDEFGH1"), None);
        assert_eq!(hit(r"C:\d\39-00 legacy.pdf", "39-0097-5QTP"), None);
        let candidate = r"C:\d\39-0097-5Q candidate.pdf";
        assert_eq!(hit(candidate, "39-0097-5QTP").unwrap().2, "name ~ 39-0097-5Q");
        assert_eq!(hit_at(candidate, "39-0097-5QTP", Strictness::Strict), None);
        assert_eq!(hit_at(r"C:\d\ABCD1.txt", "ABCD1234", Strictness::Balanced), None);
        assert_eq!(hit_at(r"C:\d\ABCD1.txt", "ABCD1234", Strictness::Relaxed).unwrap().2, "name ~ ABCD1");
    }

    #[test]
    fn exact_strictness_matches_whole_words() {
        let exact = |path, raw| hit_at(path, raw, Strictness::Exact);
        assert!(exact(r"C:\d\Report Issue G.pdf", "G").is_some());
        assert_eq!(exact(r"C:\d\OJ PQ Rig.pdf", "G"), None);
        assert!(hit(r"C:\d\OJ PQ Rig.pdf", "G").is_some());
        assert_eq!(exact(r"C:\Issue G\report.pdf", "G").unwrap().2, "Issue G");
        assert!(exact(r"C:\d\3900975QTP.pdf", "39-0097-5QTP").is_some());
        assert_eq!(exact(r"C:\d\X39-0097-5QTPZ.pdf", "39-0097-5QTP"), None);
        assert_eq!(exact(r"C:\d\ID285TH1.txt", "ID285TH12"), None);
    }

    fn content(raw: &str, segments: &[Segment]) -> Vec<Hit> {
        let queries = parse_queries(raw, false, Strictness::Balanced).unwrap();
        let mut matcher = ContentMatcher::new(&queries);
        let _ = segments.iter().try_for_each(|s| matcher.add(s));
        matcher.hits.remove(0)
    }

    #[test]
    fn a_common_word_does_not_hide_a_rare_one() {
        let mut segments: Vec<_> = (0..65).map(|i| Segment::new("valve", format!("line {i}"))).collect();
        segments.push(Segment::new("pump", "line 66"));
        let hits = content("valve pump", &segments);
        assert_eq!(hits.iter().filter(|h| h.needle == 0).count(), MAX_HITS_PER_NEEDLE);
        assert_eq!(hits.last().unwrap().location, "line 66");
    }

    #[test]
    fn joined_rows_only_add_matches_that_span_cells() {
        let row = |text: &str, joined_row| Segment { text: text.into(), location: "x".into(), row: Some(1), joined_row };
        let cells = [row("Pressure", false), row("62 psig", false), row("Pressure | 62 psig", true)];
        assert_eq!(content("pressure", &cells).len(), 1);
        assert_eq!(content("\"pressure 62\"", &cells).len(), 1);
    }

    #[test]
    fn snippets_are_cut_on_characters_and_cleaned() {
        let text = format!("{} NEE\u{7}\nDLE {}", "ß".repeat(150), "x".repeat(300));
        let start = text.find("NEE").unwrap();
        let got = snippet(&text, start..start + 3);
        assert!(got.starts_with("…ß") && got.ends_with("x…") && got.contains("NEE DLE"), "{got}");
        assert!(!got.chars().any(char::is_control));
    }
}
