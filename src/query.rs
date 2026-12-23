//! Query parsing. Every search word or phrase becomes a [`Needle`] that carries
//! its compiled patterns, so names and file contents obey the same rules.
use anyhow::{Context, Result};
use regex::{Regex, RegexBuilder};
use std::ops::Range;

/// Any run of characters that is not a letter or digit (file and folder names).
const ANY_SEPARATORS: &str = r"[^\p{L}\p{N}]*";
/// Separators tolerated inside a part number in running text (`|` joins table
/// cells). Commas are left out so items of a list are not glued together.
const TEXT_SEPARATOR: &str = r"[-_./\\|\s\u{A0}\u{2010}-\u{2015}]";
/// Part numbers shorter than this must appear literally in file contents
/// (otherwise `10.25` would match `1025`).
const TEXT_IDENTIFIER_MIN: usize = 6;
/// From this length a part number typed without separators also matches text
/// that has them (`ID284TH1` finds `ID-284-TH1`).
const TEXT_UNTYPED_GAP_MIN: usize = 8;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, clap::ValueEnum)]
#[value(rename_all = "PascalCase")]
pub enum Strictness {
    /// Whole words only, exactly as typed
    Exact,
    /// Match anywhere; partial part numbers need 90% (min 10 characters)
    Strict,
    /// Match anywhere; partial part numbers need 75% (min 8 characters)
    #[default]
    Balanced,
    /// Match anywhere; partial part numbers need 60% (min 5 characters)
    Relaxed,
}

impl Strictness {
    pub const ALL: [Self; 4] = [Self::Exact, Self::Strict, Self::Balanced, Self::Relaxed];

    /// `(min characters, min fraction)` of a part number that may stand in for
    /// the whole in a file or folder name.
    fn partial_rule(self) -> Option<(usize, f64)> {
        match self {
            Self::Exact => None,
            Self::Strict => Some((10, 0.90)),
            Self::Balanced => Some((8, 0.75)),
            Self::Relaxed => Some((5, 0.60)),
        }
    }
}

#[derive(Debug)]
pub struct Pattern {
    re: Regex,
    whole_word: bool,
}

impl Pattern {
    fn new(source: &str, case_sensitive: bool, whole_word: bool) -> Result<Self> {
        let re = RegexBuilder::new(source)
            .case_insensitive(!case_sensitive)
            .build()
            .context("The search text is too long.")?;
        Ok(Self { re, whole_word })
    }

    /// First match starting at or after byte `from`.
    pub fn find_at(&self, text: &str, mut from: usize) -> Option<Range<usize>> {
        while let Some(m) = self.re.find_at(text, from) {
            let boundary = |c: Option<char>| !c.is_some_and(char::is_alphanumeric);
            if !self.whole_word
                || (boundary(text[..m.start()].chars().next_back())
                    && boundary(text[m.end()..].chars().next()))
            {
                return Some(m.range());
            }
            from = m.start() + text[m.start()..].chars().next().map_or(1, char::len_utf8);
        }
        None
    }

    pub fn is_match(&self, text: &str) -> bool {
        self.find_at(text, 0).is_some()
    }
}

#[derive(Debug)]
pub struct Needle {
    pub text: String,
    pub case_sensitive: bool,
    /// Pattern for file and folder names.
    pub name: Pattern,
    /// Pattern for text inside files.
    pub content: Pattern,
    /// Letters and digits only, folded; set when the needle looks like a part number.
    pub compact: Option<String>,
    /// Leading parts of a part number that may stand in for it, longest first,
    /// as `(folded, as typed)`.
    pub prefixes: Vec<(String, String)>,
}

#[derive(Debug)]
pub struct Query {
    pub raw: String,
    pub needles: Vec<Needle>,
}

pub fn fold(text: &str, case_sensitive: bool) -> String {
    if case_sensitive { text.to_owned() } else { text.to_lowercase() }
}

pub fn compact(text: &str, case_sensitive: bool) -> String {
    let kept: String = text.chars().filter(char::is_ascii_alphanumeric).collect();
    fold(&kept, case_sensitive)
}

/// True for text that is probably a part number: at least four letters/digits,
/// including a digit.
fn looks_like_identifier(text: &str) -> bool {
    let compact = compact(text, true);
    let has_alpha = compact.bytes().any(|b| b.is_ascii_alphabetic());
    let has_digit = compact.bytes().any(|b| b.is_ascii_digit());
    let has_separator = compact.len() != text.trim().len();
    compact.len() >= 4 && has_digit && (has_alpha || !has_separator || compact.len() >= 5)
}

/// Literal text, except that a space also matches line breaks and the ` | `
/// placed between table cells, and `ss` equals `ß` when case is ignored.
fn literal_pattern(text: &str, case_sensitive: bool) -> String {
    let words: Vec<String> = text.split_whitespace().map(regex::escape).collect();
    let pattern = words.join(r"[\s|]+");
    if case_sensitive {
        return pattern;
    }
    Regex::new("(?i)ss|ß").unwrap().replace_all(&pattern, "(?:ss|ß)").into_owned()
}

/// The needle's letters and digits, tolerating separators in running text.
fn text_identifier_pattern(text: &str, compact_len: usize, whole_word: bool) -> String {
    let untyped_gap = compact_len >= TEXT_UNTYPED_GAP_MIN && !whole_word;
    let mut pattern = String::new();
    let mut gap = None;
    for c in text.chars() {
        if !c.is_ascii_alphanumeric() {
            // A typed space stands for any amount of white space.
            gap = if c.is_whitespace() { Some("*") } else { gap.or(Some("{0,3}")) };
            continue;
        }
        let gap = gap.take().or(untyped_gap.then_some("{0,2}"));
        if let (false, Some(repeat)) = (pattern.is_empty(), gap) {
            pattern += TEXT_SEPARATOR;
            pattern += repeat;
        }
        pattern.push(c);
    }
    pattern
}

/// Leading parts of `text` long enough to satisfy `rule`, longest first.
fn qualifying_prefixes(text: &str, case_sensitive: bool, rule: (usize, f64)) -> Vec<(String, String)> {
    let total = compact(text, true).len();
    let min = rule.0.max((total as f64 * rule.1 - 1e-9).ceil() as usize);
    let mut seen = 0;
    let mut prefixes = Vec::new();
    for (i, c) in text.char_indices() {
        let end = i + c.len_utf8();
        seen += usize::from(c.is_ascii_alphanumeric());
        if seen >= min && end < text.len() {
            prefixes.push((fold(&text[..end], case_sensitive), text[..end].to_owned()));
        }
    }
    prefixes.reverse();
    prefixes
}

impl Needle {
    fn new(text: &str, case_sensitive: bool, strictness: Strictness) -> Result<Self> {
        let whole_word = strictness == Strictness::Exact;
        let compact = looks_like_identifier(text).then(|| compact(text, case_sensitive));
        let literal = literal_pattern(text, case_sensitive);

        let groups: Vec<&str> = text.split(|c: char| !c.is_alphanumeric()).filter(|g| !g.is_empty()).collect();
        let name = match &compact {
            _ if whole_word && !groups.is_empty() => groups.join(ANY_SEPARATORS),
            Some(_) => {
                let chars = text.chars().filter(char::is_ascii_alphanumeric);
                chars.map(String::from).collect::<Vec<_>>().join(ANY_SEPARATORS)
            }
            None => literal.clone(),
        };
        let content = match &compact {
            Some(c) if c.len() >= TEXT_IDENTIFIER_MIN => text_identifier_pattern(text, c.len(), whole_word),
            _ => literal,
        };
        // A term without letters or digits has no word boundaries to check.
        let whole_word = whole_word && !groups.is_empty();
        Ok(Self {
            name: Pattern::new(&name, case_sensitive, whole_word)?,
            content: Pattern::new(&content, case_sensitive, whole_word)?,
            prefixes: match (strictness.partial_rule(), &compact) {
                (Some(rule), Some(_)) => qualifying_prefixes(text, case_sensitive, rule),
                _ => Vec::new(),
            },
            compact,
            text: text.to_owned(),
            case_sensitive,
        })
    }
}

/// Split `raw` into independent searches on `;`, and each search into words and
/// `"quoted phrases"` that must all be found. Only double quotes are special, so
/// apostrophes and backslashes can be searched for. A missing closing quote runs
/// to the end of the text.
pub fn parse_queries(raw: &str, case_sensitive: bool, strictness: Strictness) -> Result<Vec<Query>> {
    let mut parsed: Vec<(String, Vec<String>)> = vec![Default::default()];
    let mut token = String::new();
    let mut quoted = false;
    // The trailing `;` closes the last search without a special case.
    for c in raw.chars().map(Some).chain([None]) {
        let c = c.unwrap_or_else(|| { quoted = false; ';' });
        let (text, tokens) = parsed.last_mut().unwrap();
        let boundary = c == '"' || (!quoted && (c == ';' || c.is_whitespace()));
        if !boundary {
            token.push(c);
            text.push(c);
            continue;
        }
        if !token.trim().is_empty() {
            tokens.push(token.trim().to_owned());
        }
        token.clear();
        match c {
            '"' => { quoted = !quoted; text.push(c) }
            ';' => parsed.push(Default::default()),
            _ => text.push(c),
        }
    }

    let mut queries: Vec<Query> = Vec::new();
    let mut seen_queries: Vec<Vec<String>> = Vec::new();
    for (text, tokens) in parsed {
        let mut keys: Vec<String> = Vec::new();
        let mut needles = Vec::new();
        for token in tokens {
            let key = fold(&token, case_sensitive);
            if !keys.contains(&key) {
                keys.push(key);
                needles.push(Needle::new(&token, case_sensitive, strictness)?);
            }
        }
        if !needles.is_empty() && !seen_queries.contains(&keys) {
            seen_queries.push(keys);
            queries.push(Query { raw: text.trim().to_owned(), needles });
        }
    }
    Ok(queries)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn needles(raw: &str) -> Vec<Vec<String>> {
        let queries = parse_queries(raw, false, Strictness::Balanced).unwrap();
        queries.into_iter().map(|q| q.needles.into_iter().map(|n| n.text).collect()).collect()
    }

    #[test]
    fn splits_words_phrases_and_searches() {
        assert_eq!(needles(r#"valve "shut off""#), [["valve", "shut off"]]);
        assert_eq!(needles("reprime; ; valve;"), [["reprime"], ["valve"]]);
        assert_eq!(needles(r#""a; b" c"#), [["a; b", "c"]]);
        assert!(needles(" ; \"\" ").is_empty());
    }

    #[test]
    fn repeated_words_and_searches_are_dropped() {
        assert_eq!(needles("Pump pump"), [["Pump"]]);
        assert_eq!(needles("pump; PUMP"), [["pump"]]);
        assert_eq!(parse_queries("Pump pump", true, Strictness::Balanced).unwrap()[0].needles.len(), 2);
    }

    #[test]
    fn quotes_apostrophes_and_backslashes() {
        assert_eq!(needles("Diego's pump"), [["Diego's", "pump"]]);
        assert_eq!(needles(r"787\Reports"), [[r"787\Reports"]]);
        assert_eq!(needles(r#"alpha "beta gamma"#), [["alpha", "beta gamma"]]);
    }

    fn in_text(needle: &str, text: &str, strictness: Strictness) -> bool {
        parse_queries(needle, false, strictness).unwrap()[0].needles[0].content.is_match(text)
    }

    #[test]
    fn part_numbers_in_text_ignore_separators() {
        for text in ["39-0097-5010", "39 0097 5010", "39_0097_5010", "3900975010", "39\u{2013}0097\u{2013}5010", "39-0097-\n5010"] {
            assert!(in_text("39-0097-5010", text, Strictness::Balanced), "{text}");
            assert!(in_text("39-0097-5010", text, Strictness::Exact), "{text}");
            assert!(in_text("3900975010", text, Strictness::Balanced), "{text}");
        }
        assert!(!in_text("39-0097-5010", "39-0097-5011", Strictness::Balanced));
        assert!(!in_text("39-0097-5010", "39, about 0097 5010", Strictness::Balanced));
        assert!(!in_text("10.25", "1025", Strictness::Balanced));
    }

    #[test]
    fn exact_means_whole_words_in_text() {
        assert!(in_text("G", "Issue G.", Strictness::Exact));
        assert!(!in_text("G", "meeting", Strictness::Exact));
        assert!(in_text("G", "meeting", Strictness::Balanced));
        // The first candidate fails the boundary check, a later one passes.
        assert!(in_text("pump", "pumps and a pump", Strictness::Exact));
    }

    #[test]
    fn phrases_cross_line_breaks_and_table_cells() {
        assert!(in_text("\"shut off valve\"", "the shut\noff  valve", Strictness::Balanced));
        assert!(in_text("\"Delivery Pressure 62\"", "Delivery Pressure | 62 psig", Strictness::Balanced));
        assert!(in_text("\"Delivery Pressure 62\"", "Delivery Pressure      62", Strictness::Balanced));
        assert!(!in_text("\"shut off\"", "shutoff", Strictness::Balanced));
        assert!(in_text("STRASSE", "Hauptstraße", Strictness::Balanced));
    }
}
