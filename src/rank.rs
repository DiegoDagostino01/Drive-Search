//! Turns one file's hits into a scored result.
use crate::matching::{Hit, Kind};
use crate::query::Query;
use chrono::{DateTime, Local, TimeDelta};
use std::path::{Path, PathBuf};
use std::time::SystemTime;

const CONTENT_CAP: f64 = 50.0;
const RECENT_BONUS: f64 = 5.0;
const RECENT_DAYS: i64 = 30;
const MAX_CONTENT_EVIDENCE: usize = 5;

#[derive(Clone, Debug)]
pub struct Match {
    pub path: PathBuf,
    pub kind: Kind,
    pub score: f64,
    pub snippet: String,
    pub location: String,
    pub modified: DateTime<Local>,
    pub size: u64,
    /// The search text this result belongs to.
    pub query: String,
    pub evidence: Vec<String>,
}

impl Match {
    pub fn file_name(&self) -> String {
        self.path.file_name().unwrap_or_default().to_string_lossy().into_owned()
    }

    pub fn modified_text(&self) -> String {
        self.modified.format("%Y-%m-%d %H:%M").to_string()
    }
}

/// Score a file for one query, or `None` unless every search word was found.
pub fn rank_file(query: &Query, hits: &[Hit], path: &Path, size: u64, modified: SystemTime, now: DateTime<Local>) -> Option<Match> {
    let needles = 0..query.needles.len();
    if !needles.clone().all(|i| hits.iter().any(|h| h.needle == i)) {
        return None;
    }
    let has = |kind| hits.iter().any(|h| h.kind == kind);
    let content: Vec<&Hit> = hits.iter().filter(|h| h.kind == Kind::Content).collect();
    let modified = DateTime::<Local>::from(modified);
    let recent = modified >= now - TimeDelta::days(RECENT_DAYS);

    let name_score = hits.iter().filter(|h| h.kind != Kind::Content).map(|h| h.score).fold(0.0, f64::max);
    let content_score = content.iter().map(|h| h.score).sum::<f64>().min(CONTENT_CAP);
    let agreement = match (has(Kind::Name), has(Kind::Folder), has(Kind::Content)) {
        (true, true, true) => 23.0,
        (true, false, true) => 10.0,
        (false, true, true) => 8.0,
        _ => 0.0,
    };

    let mut evidence = Vec::new();
    for hit in hits {
        let needle = &query.needles[hit.needle].text;
        match hit.kind {
            Kind::Name => evidence.push(format!("filename matched '{needle}': {}", hit.snippet)),
            Kind::Folder => evidence.push(format!("folder matched '{needle}': {}", hit.location)),
            Kind::Content => {}
        }
    }
    // One line per search word in turn, so every word is represented.
    let by_needle: Vec<Vec<&&Hit>> = needles.map(|i| content.iter().filter(|h| h.needle == i).collect()).collect();
    let longest = by_needle.iter().map(Vec::len).max().unwrap_or(0);
    let in_turn = (0..longest).flat_map(|round| by_needle.iter().filter_map(move |hits| hits.get(round)));
    for hit in in_turn.take(MAX_CONTENT_EVIDENCE) {
        evidence.push(format!("content matched '{}' at {}: {}", query.needles[hit.needle].text, hit.location, hit.snippet));
    }
    if recent {
        evidence.push("recent file boost applied".into());
    }

    let shown = content.first().copied().or(hits.first())?;
    Some(Match {
        path: path.to_owned(),
        kind: shown.kind,
        score: name_score + content_score + agreement + if recent { RECENT_BONUS } else { 0.0 },
        snippet: shown.snippet.clone(),
        location: shown.location.clone(),
        modified,
        size,
        query: query.raw.clone(),
        evidence,
    })
}

/// Best first; ties go to the newer file, then alphabetically.
pub fn sort(results: &mut [Match]) {
    results.sort_by(|a, b| {
        b.score.total_cmp(&a.score).then(b.modified.cmp(&a.modified)).then_with(|| a.path.cmp(&b.path))
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::matching::SCORE_CONTENT;
    use crate::query::{Strictness, parse_queries};

    fn hit(kind: Kind, needle: usize, score: f64) -> Hit {
        Hit { kind, needle, score, snippet: "snippet".into(), location: "loc".into() }
    }

    fn rank(raw: &str, hits: &[Hit], modified: SystemTime) -> Option<Match> {
        let query = parse_queries(raw, false, Strictness::Balanced).unwrap().remove(0);
        rank_file(&query, hits, Path::new("a.txt"), 1, modified, Local::now())
    }

    #[test]
    fn scoring_rules() {
        let old = SystemTime::UNIX_EPOCH;
        let text = |n| vec![hit(Kind::Content, 0, SCORE_CONTENT); n];
        assert_eq!(rank("a", &text(10), old).unwrap().score, 50.0);
        assert_eq!(rank("a", &text(1), SystemTime::now()).unwrap().score, 15.0);
        assert_eq!(rank("a", &[hit(Kind::Folder, 0, 25.0)], old).unwrap().score, 25.0);
        let both = [hit(Kind::Name, 0, 50.0), hit(Kind::Content, 0, 10.0)];
        assert_eq!(rank("a", &both, old).unwrap().score, 70.0);
        assert_eq!(rank("a", &both, old).unwrap().kind, Kind::Content);
    }

    #[test]
    fn every_word_is_required_and_shown() {
        let old = SystemTime::UNIX_EPOCH;
        let mut hits = vec![hit(Kind::Content, 0, 10.0); 5];
        assert!(rank("valve pump", &hits, old).is_none());
        hits.push(hit(Kind::Content, 1, 10.0));
        let evidence = rank("valve pump", &hits, old).unwrap().evidence;
        assert_eq!(evidence.len(), 5);
        assert!(evidence[1].contains("'pump'"));
    }
}
