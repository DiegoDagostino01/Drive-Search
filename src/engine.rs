//! The search pipeline.
//!
//! The calling thread takes batches of files from the scanner, matches names,
//! and hands readable files to a pool of reader threads. A file is scored as soon
//! as everything about it is known, so live results equal final results and only
//! matching files are kept in memory.
use crate::extract::{self, Format, Segment};
use crate::index::Index;
use crate::matching::{ContentMatcher, FolderMatches, Hits, match_name};
use crate::query::Query;
use crate::rank::{self, Match};
use crate::scanner::{self, Batch, ScanOptions};
use anyhow::{Result, anyhow};
use chrono::{DateTime, Local};
use crossbeam_channel::{Receiver, Sender, never, select, unbounded};
use std::collections::{HashMap, VecDeque};
use std::fmt::Display;
use std::ops::ControlFlow;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime};

pub const DEFAULT_READERS: usize = 32;
pub const DEFAULT_MAX_CONTENT_MB: u64 = 20;
/// Files handed to the readers ahead of time, per reader.
const QUEUED_PER_READER: usize = 4;
/// Parsers are recursive and files are untrusted; the stack is only reserved.
const READER_STACK: usize = 64 * 1024 * 1024;
const PROGRESS_INTERVAL: Duration = Duration::from_millis(50);
const CANCEL_POLL: Duration = Duration::from_millis(50);
/// Give up on the files being read if none finishes for this long.
const STALLED: Duration = Duration::from_secs(120);
/// Results sent live per search; the full list comes at the end.
const LIVE_RESULTS: usize = 1000;
/// Rough limit on memory used by files being parsed at the same time.
const MEMORY_BUDGET: u64 = 1024 * 1024 * 1024;
const ONLINE_ONLY: &str = "kept online only; reading it would download it";
/// Gaps listed per kind, so a huge drive cannot fill memory; all are counted.
pub const MAX_GAPS_LISTED: usize = 1000;

pub struct Options {
    pub roots: Vec<PathBuf>,
    pub queries: Vec<Query>,
    pub scan: ScanOptions,
    /// Search inside files too.
    pub content: bool,
    /// Larger files are matched by name only.
    pub max_content: u64,
    pub readers: usize,
    /// Results kept per query; 0 keeps all.
    pub top: usize,
    pub index: Option<Arc<Index>>,
    /// Open online-only files (such as OneDrive placeholders), which downloads them.
    pub read_online: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            roots: Vec::new(),
            queries: Vec::new(),
            scan: ScanOptions::default(),
            content: false,
            max_content: DEFAULT_MAX_CONTENT_MB * 1024 * 1024,
            readers: DEFAULT_READERS,
            top: 0,
            index: None,
            read_online: false,
        }
    }
}

#[derive(Clone, Debug)]
pub enum Event {
    Progress {
        /// Still walking folders, so `to_read` can grow.
        scanning: bool,
        scanned: u64,
        read: u64,
        to_read: u64,
        current: String,
    },
    Found(Match),
}

#[derive(Clone, Debug, Default)]
pub struct Counts {
    /// Files seen by name.
    pub scanned: u64,
    /// Files whose text was searched.
    pub read: u64,
    /// Files that could not be opened or understood.
    pub failed: u64,
    /// Files that opened but contained no text, such as scanned PDFs.
    pub no_text: u64,
    /// Files not read because they exceed the content size limit.
    pub too_large: u64,
    /// Folders that could not be listed.
    pub folders_failed: u64,
    /// Online-only files that were not read, to avoid downloading them.
    pub online_only: u64,
}

impl Counts {
    /// What the search could not look at, so a miss is never silent.
    pub fn gaps(&self) -> Vec<String> {
        let of = |n: u64, one: &str, many: &str| (n > 0).then(|| format!("{n} {}", if n == 1 { one } else { many }));
        [
            of(self.folders_failed, "folder could not be opened", "folders could not be opened"),
            of(self.failed, "file could not be read", "files could not be read"),
            of(self.no_text, "file has no searchable text", "files have no searchable text"),
            of(self.too_large, "file was too large to search inside", "files were too large to search inside"),
            of(self.online_only, "online-only file was not read", "online-only files were not read"),
        ]
        .into_iter()
        .flatten()
        .collect()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GapKind {
    Folder,
    Unreadable,
    NoText,
    TooLarge,
    OnlineOnly,
}

impl GapKind {
    pub const ALL: [Self; 5] = [Self::Folder, Self::Unreadable, Self::NoText, Self::TooLarge, Self::OnlineOnly];

    pub fn label(self) -> &'static str {
        match self {
            Self::Folder => "Folders that could not be opened",
            Self::Unreadable => "Files that could not be read",
            Self::NoText => "Files with no searchable text",
            Self::TooLarge => "Files too large to search inside",
            Self::OnlineOnly => "Online-only files that were not read",
        }
    }
}

/// Something the search could not look at.
#[derive(Clone, Debug)]
pub struct Gap {
    pub kind: GapKind,
    pub path: PathBuf,
    pub reason: String,
}

/// Counts every gap but lists only the first of each kind.
#[derive(Debug, Default)]
pub struct GapLog {
    counts: [u64; GapKind::ALL.len()],
    listed: Vec<Gap>,
}

impl GapLog {
    pub fn add(&mut self, kind: GapKind, path: &Path, reason: impl Display) {
        let count = &mut self.counts[kind as usize];
        *count += 1;
        if *count <= MAX_GAPS_LISTED as u64 {
            self.listed.push(Gap { kind, path: path.to_owned(), reason: short(reason) });
        }
    }

    pub fn count(&self, kind: GapKind) -> u64 {
        self.counts[kind as usize]
    }

    /// Ordered by kind, then path.
    fn into_listed(mut self) -> Vec<Gap> {
        self.listed.sort_by(|a, b| (a.kind as u8, &a.path).cmp(&(b.kind as u8, &b.path)));
        self.listed
    }
}

/// One line for each kind that has more gaps than are listed.
pub fn cut_notes(counts: &Counts, gaps: &[Gap]) -> impl Iterator<Item = String> {
    GapKind::ALL.into_iter().filter_map(|kind| {
        let total = match kind {
            GapKind::Folder => counts.folders_failed,
            GapKind::Unreadable => counts.failed,
            GapKind::NoText => counts.no_text,
            GapKind::TooLarge => counts.too_large,
            GapKind::OnlineOnly => counts.online_only,
        };
        let listed = gaps.iter().filter(|g| g.kind == kind).count() as u64;
        (listed < total).then(|| format!("{}: the first {} of {} are listed.", kind.label(), grouped(listed), grouped(total)))
    })
}

/// `1234567` -> `1,234,567`
pub fn grouped(n: u64) -> String {
    let digits = n.to_string();
    let mut text = String::new();
    for (i, digit) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            text.push(',');
        }
        text.push(digit);
    }
    text
}

/// Some parser errors quote pages of raw file data.
fn short(reason: impl Display) -> String {
    reason.to_string().chars().filter(|c| !c.is_control()).take(200).collect()
}

#[derive(Debug, Default)]
pub struct Outcome {
    /// Ranked, grouped by query in the order given.
    pub results: Vec<Match>,
    /// Matching files before `top` was applied.
    pub matched: usize,
    pub counts: Counts,
    pub cancelled: bool,
    /// What was not searched, at most [`MAX_GAPS_LISTED`] of each kind.
    pub gaps: Vec<Gap>,
}

struct Job {
    path: PathBuf,
    format: Format,
    size: u64,
    modified: SystemTime,
    hits: Hits,
    /// Online-only, so only text saved in the index may be searched.
    cached_only: bool,
}

enum Read {
    Searched(Hits),
    NoText,
    Failed(Hits, String),
    OnlineOnly,
}

/// What the reader threads share.
struct Readers {
    queries: Vec<Query>,
    index: Option<Arc<Index>>,
    cancel: Arc<AtomicBool>,
    memory: Budget,
}

/// Counting semaphore for bytes. One oversized request is let through alone.
struct Budget {
    used: Mutex<u64>,
    freed: Condvar,
}

impl Budget {
    fn with<T>(&self, bytes: u64, work: impl FnOnce() -> T) -> T {
        let bytes = bytes.min(MEMORY_BUDGET);
        let mut used = self.freed.wait_while(self.used.lock().unwrap(), |used| *used > 0 && *used + bytes > MEMORY_BUDGET).unwrap();
        *used += bytes;
        drop(used);
        let result = work();
        *self.used.lock().unwrap() -= bytes;
        self.freed.notify_all();
        result
    }
}

fn read_file(job: &Job, shared: &Readers) -> Read {
    let mut matcher = ContentMatcher::new(&shared.queries);
    let mut any_text = false;
    if let Some(cached) = shared.index.as_ref().and_then(|i| i.get(&job.path, job.size, job.modified)) {
        let _ = cached.iter().try_for_each(|s| matcher.add(s));
        return if cached.is_empty() { Read::NoText } else { Read::Searched(matcher.hits) };
    }
    if job.cached_only {
        return Read::OnlineOnly;
    }

    // ponytail: a fixed multiple stands in for real parser memory; measure per
    // format if large --max-content-size values ever run out of memory.
    let estimate = job.size * if job.format.is_zipped() { 10 } else { 3 };
    let result = shared.memory.with(estimate, || {
        let mut stored: Vec<Segment> = Vec::new();
        let mut done = false;
        let mut sink = |segment: Segment| {
            any_text = true;
            done = done || matcher.add(&segment).is_break();
            if shared.index.is_some() {
                stored.push(segment); // the index needs the whole text
                return ControlFlow::Continue(());
            }
            if done { ControlFlow::Break(()) } else { ControlFlow::Continue(()) }
        };
        let work = std::panic::AssertUnwindSafe(|| -> Result<()> {
            let data = std::fs::read(&job.path)?;
            extract::extract(job.format, data, &mut sink)
        });
        std::panic::catch_unwind(work).unwrap_or_else(|_| Err(anyhow!("the parser crashed on this file")))?;
        if let Some(index) = &shared.index {
            index.put(&job.path, job.size, job.modified, &stored);
        }
        anyhow::Ok(())
    });
    match result {
        Err(error) => {
            let reason = short(format_args!("{error:#}"));
            log::warn!("Could not read {}: {reason}", job.path.display());
            Read::Failed(matcher.hits, reason)
        }
        Ok(()) if any_text => Read::Searched(matcher.hits),
        Ok(()) => Read::NoText,
    }
}

fn start_readers(count: usize, shared: &Arc<Readers>, jobs: &Receiver<(u64, Arc<Job>)>, done: &Sender<(u64, Read)>) {
    for i in 0..count.max(1) {
        let (shared, jobs, done) = (shared.clone(), jobs.clone(), done.clone());
        let thread = std::thread::Builder::new().name(format!("read-{i}")).stack_size(READER_STACK);
        let work = move || {
            for (id, job) in jobs {
                if shared.cancel.load(Ordering::Relaxed) || done.send((id, read_file(&job, &shared))).is_err() {
                    return;
                }
            }
        };
        thread.spawn(work).expect("cannot start a reader thread");
    }
}

/// Scores files and keeps the best of them.
struct Collector<'a> {
    now: DateTime<Local>,
    top: usize,
    per_query: Vec<Vec<Match>>,
    matched: Vec<usize>,
    on_event: &'a mut dyn FnMut(Event),
}

impl Collector<'_> {
    fn finish_file(&mut self, queries: &[Query], job: &Job, content: Option<Hits>) {
        let mut content = content.unwrap_or_default().into_iter();
        for (i, (query, name_hits)) in queries.iter().zip(&job.hits).enumerate() {
            let mut hits = name_hits.clone();
            hits.extend(content.next().unwrap_or_default());
            let Some(found) = rank::rank_file(query, &hits, &job.path, job.size, job.modified, self.now) else { continue };
            self.matched[i] += 1;
            if self.matched[i] <= LIVE_RESULTS {
                (self.on_event)(Event::Found(found.clone()));
            }
            let kept = &mut self.per_query[i];
            kept.push(found);
            // Trim now and then, so a very common word cannot fill memory.
            if self.top > 0 && kept.len() >= self.top.saturating_mul(4).max(4096) {
                rank::sort(kept);
                kept.truncate(self.top);
            }
        }
    }

    fn results(self) -> (Vec<Match>, usize) {
        let mut all = Vec::new();
        for mut kept in self.per_query {
            rank::sort(&mut kept);
            if self.top > 0 {
                kept.truncate(self.top);
            }
            all.append(&mut kept);
        }
        (all, self.matched.iter().sum())
    }
}

/// Run a search. Setting `cancel` ends it within a moment and returns what was
/// found so far; reads already under way finish in the background.
pub fn run_search(options: Options, cancel: Arc<AtomicBool>, on_event: &mut dyn FnMut(Event)) -> Outcome {
    let _awake = KeepAwake::new();
    // Shared with the scan threads.
    let gaps = Arc::new(Mutex::new(GapLog::default()));
    let add_gap = |kind, path: &Path, reason: &str| gaps.lock().unwrap().add(kind, path, reason);
    // Separate from `cancel`, which belongs to the caller.
    let stop_scan = Arc::new(AtomicBool::new(false));
    let batches = scanner::scan(&options.roots, options.scan, stop_scan.clone(), gaps.clone());

    let query_count = options.queries.len();
    let shared = Arc::new(Readers {
        queries: options.queries,
        index: options.index,
        cancel: cancel.clone(),
        memory: Budget { used: Mutex::new(0), freed: Condvar::new() },
    });
    let queries = &shared.queries;
    let (job_sender, jobs) = unbounded();
    let (done_sender, done) = unbounded();
    let max_in_flight = options.readers.max(1) * QUEUED_PER_READER;
    let mut readers_started = false;

    let mut collector = Collector {
        now: Local::now(),
        top: options.top,
        per_query: vec![Vec::new(); query_count],
        matched: vec![0; query_count],
        on_event,
    };
    let mut counts = Counts::default();
    let mut waiting: VecDeque<Job> = VecDeque::new();
    let mut in_flight: HashMap<u64, Arc<Job>> = HashMap::new();
    let (mut scanning, mut submitted, mut finished) = (true, 0, 0);
    let mut last_progress: Option<Instant> = None;
    let mut last_read = Instant::now();
    let mut current = PathBuf::new();
    let no_batches = never::<Batch>();

    let cancelled = loop {
        if cancel.load(Ordering::Relaxed) {
            break true;
        }
        while in_flight.len() < max_in_flight {
            let Some(job) = waiting.pop_front() else { break };
            if !std::mem::replace(&mut readers_started, true) {
                start_readers(options.readers, &shared, &jobs, &done_sender);
            }
            if in_flight.is_empty() {
                last_read = Instant::now();
            }
            let job = Arc::new(job);
            submitted += 1;
            in_flight.insert(submitted, job.clone());
            let _ = job_sender.send((submitted, job));
        }
        if !scanning && in_flight.is_empty() && waiting.is_empty() {
            break false;
        }
        if last_progress.is_none_or(|t| t.elapsed() >= PROGRESS_INTERVAL) {
            last_progress = Some(Instant::now());
            (collector.on_event)(Event::Progress {
                scanning,
                scanned: counts.scanned,
                read: finished,
                to_read: submitted + waiting.len() as u64,
                current: current.display().to_string(),
            });
        }

        // Only take more files once the readers have room, which bounds memory.
        let batches = if scanning && waiting.is_empty() { &batches } else { &no_batches };
        select! {
            recv(batches) -> batch => match batch {
                Err(_) => scanning = false,
                Ok(batch) => {
                    let folders = FolderMatches::new(&batch.dir, queries);
                    for file in batch.files {
                        counts.scanned += 1;
                        let name = file.name.to_string_lossy();
                        let hits = match_name(queries, &folders, &batch.dir, &name);
                        let format = if options.content { Format::of(&name) } else { None };
                        if format.is_none() && hits.iter().all(Vec::is_empty) {
                            continue;
                        }
                        let path = batch.dir.join(&file.name);
                        let cached_only = file.online_only && !options.read_online;
                        let job = Job { path, format: format.unwrap_or(Format::Text), size: file.size, modified: file.modified, hits, cached_only };
                        if format.is_none() {
                            collector.finish_file(queries, &job, None);
                        } else if file.size > options.max_content {
                            let size = format!("{:.1} MB, over the size limit", file.size as f64 / (1024.0 * 1024.0));
                            add_gap(GapKind::TooLarge, &job.path, &size);
                            collector.finish_file(queries, &job, None);
                        } else if cached_only && shared.index.is_none() {
                            add_gap(GapKind::OnlineOnly, &job.path, ONLINE_ONLY);
                            collector.finish_file(queries, &job, None);
                        } else {
                            waiting.push_back(job);
                        }
                    }
                    if finished == 0 { current = batch.dir; }
                }
            },
            recv(done) -> read => {
                last_read = Instant::now();
                // Files given up on (below) may still report in; ignore them.
                let Ok((id, read)) = read else { continue };
                let Some(job) = in_flight.remove(&id) else { continue };
                finished += 1;
                let hits = match read {
                    Read::Searched(hits) => { counts.read += 1; Some(hits) }
                    Read::NoText => { add_gap(GapKind::NoText, &job.path, "no text found, as in a scanned document"); None }
                    Read::Failed(hits, reason) => { add_gap(GapKind::Unreadable, &job.path, &reason); Some(hits) }
                    Read::OnlineOnly => { add_gap(GapKind::OnlineOnly, &job.path, ONLINE_ONLY); None }
                };
                collector.finish_file(queries, &job, hits);
                current.clone_from(&job.path);
            },
            default(CANCEL_POLL) => {}
        }

        if !in_flight.is_empty() && last_read.elapsed() >= STALLED {
            for (_, job) in in_flight.drain() {
                log::warn!("Gave up reading {}: nothing finished for {STALLED:?}", job.path.display());
                add_gap(GapKind::Unreadable, &job.path, &format!("gave up: no file finished reading for {} seconds", STALLED.as_secs()));
                finished += 1;
                collector.finish_file(queries, &job, None);
            }
            // The old readers may be stuck for good; they exit by themselves if not.
            start_readers(options.readers, &shared, &jobs, &done_sender);
            last_read = Instant::now();
        }
    };

    stop_scan.store(true, Ordering::Relaxed);
    // Files not read yet can still match by name.
    for job in in_flight.into_values().chain(waiting.into_iter().map(Arc::new)) {
        collector.finish_file(queries, &job, None);
    }
    if let Some(index) = &shared.index {
        index.flush();
    }
    let gaps = std::mem::take(&mut *gaps.lock().unwrap());
    counts.folders_failed = gaps.count(GapKind::Folder);
    counts.failed = gaps.count(GapKind::Unreadable);
    counts.no_text = gaps.count(GapKind::NoText);
    counts.too_large = gaps.count(GapKind::TooLarge);
    counts.online_only = gaps.count(GapKind::OnlineOnly);
    let (results, matched) = collector.results();
    Outcome { results, matched, counts, cancelled, gaps: gaps.into_listed() }
}

/// Keeps the PC from sleeping (the screen may still turn off) while it exists.
/// Windows tracks this per thread, so each search has its own request.
struct KeepAwake;

impl KeepAwake {
    fn new() -> Self {
        #[cfg(windows)]
        Self::set(windows_sys::Win32::System::Power::ES_SYSTEM_REQUIRED);
        Self
    }

    #[cfg(windows)]
    fn set(flags: u32) {
        use windows_sys::Win32::System::Power::{ES_CONTINUOUS, SetThreadExecutionState};
        // SAFETY: takes flags by value and has no memory effects.
        unsafe { SetThreadExecutionState(ES_CONTINUOUS | flags) };
    }
}

impl Drop for KeepAwake {
    fn drop(&mut self) {
        #[cfg(windows)]
        Self::set(0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::matching::Kind;
    use crate::query::{Strictness, parse_queries};
    use std::path::Path;

    fn folder(files: &[(&str, &str)]) -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        for (name, text) in files {
            std::fs::write(dir.path().join(name), text).unwrap();
        }
        dir
    }

    fn options(dir: &Path, query: &str, content: bool) -> Options {
        let queries = parse_queries(query, false, Strictness::Balanced).unwrap();
        Options { roots: vec![dir.to_owned()], queries, content, ..Default::default() }
    }

    fn names(outcome: &Outcome) -> Vec<String> {
        let mut names: Vec<_> = outcome.results.iter().map(Match::file_name).collect();
        names.sort();
        names
    }

    fn run(options: Options) -> Outcome {
        run_search(options, Default::default(), &mut |_| {})
    }

    #[test]
    fn words_may_be_split_between_name_and_content() {
        let dir = folder(&[
            ("reprime_report.txt", "the pump runs"),
            ("reprime_only.txt", "nothing"),
            ("pump_notes.txt", "the pump runs"),
            ("both.txt", "pump then reprime"),
        ]);
        let mut live = Vec::new();
        let outcome = run_search(options(dir.path(), "reprime pump", true), Default::default(), &mut |event| {
            if let Event::Found(m) = event { live.push(m.file_name()) }
        });
        live.sort();
        assert_eq!(names(&outcome), ["both.txt", "reprime_report.txt"]);
        assert_eq!(live, names(&outcome), "live results are the final results");
        assert_eq!((outcome.counts.scanned, outcome.counts.read), (4, 4));
        assert!(names(&run(options(dir.path(), "reprime pump", false))).is_empty());
    }

    #[test]
    fn separate_searches_are_ranked_and_trimmed_separately() {
        let dir = folder(&[("reprime a.txt", "x"), ("reprime b.txt", "x"), ("valve.txt", "reprime")]);
        let outcome = run(Options { top: 1, ..options(dir.path(), "valve; reprime", true) });
        let found: Vec<_> = outcome.results.iter().map(|m| (m.query.as_str(), m.score)).collect();
        assert_eq!(found, [("valve", 105.0), ("reprime", 55.0)]);
        assert_eq!(outcome.matched, 4);
    }

    #[test]
    fn every_gap_is_counted() {
        let dir = folder(&[("bad.pdf", "not a pdf"), ("empty.txt", ""), ("big pump.txt", &"pump ".repeat(1000)), ("ok.txt", "pump")]);
        let other = tempfile::tempdir().unwrap();
        let missing = other.path().join("missing");
        let mut wanted = Options { max_content: 1000, ..options(dir.path(), "pump", true) };
        wanted.roots.push(missing.clone());
        let outcome = run(wanted);
        assert_eq!(names(&outcome), ["big pump.txt", "ok.txt"]);
        assert_eq!(outcome.results.iter().filter(|m| m.kind == Kind::Name).count(), 1);
        let c = &outcome.counts;
        assert_eq!((c.read, c.folders_failed, c.failed, c.no_text, c.too_large), (1, 1, 1, 1, 1));
        assert_eq!(c.gaps().len(), 4);

        let listed: Vec<_> = outcome.gaps.iter().map(|g| (g.kind, g.path.clone())).collect();
        let expected = [
            (GapKind::Folder, missing),
            (GapKind::Unreadable, dir.path().join("bad.pdf")),
            (GapKind::NoText, dir.path().join("empty.txt")),
            (GapKind::TooLarge, dir.path().join("big pump.txt")),
        ];
        assert_eq!(listed, expected);
        let reasons: Vec<_> = outcome.gaps.iter().map(|g| g.reason.as_str()).collect();
        assert!(reasons[0].contains("os error"), "{}", reasons[0]);
        assert!(!reasons[1].is_empty() && !reasons[1].contains("os error"), "damaged, not refused: {}", reasons[1]);
        assert!(reasons[3].starts_with("0.0 MB"), "{}", reasons[3]);
    }

    #[test]
    #[cfg(windows)]
    fn a_refused_file_gives_the_reason_windows_gave() {
        use std::os::windows::fs::OpenOptionsExt;
        let dir = folder(&[("locked.txt", "pump")]);
        // Held without sharing, so nothing else can open it.
        let _held = std::fs::OpenOptions::new().read(true).share_mode(0).open(dir.path().join("locked.txt")).unwrap();
        let outcome = run(options(dir.path(), "pump", true));
        assert_eq!((outcome.counts.failed, outcome.gaps.len()), (1, 1));
        assert!(outcome.gaps[0].reason.contains("os error 32"), "{}", outcome.gaps[0].reason);
    }

    #[test]
    fn the_gap_list_is_bounded_but_the_count_is_not() {
        let mut log = GapLog::default();
        for _ in 0..MAX_GAPS_LISTED + 5 {
            log.add(GapKind::Folder, Path::new("a"), "no");
        }
        log.add(GapKind::Unreadable, Path::new("b"), format!("bad\r\n\u{1b}{}", "x".repeat(500)));
        assert_eq!(log.count(GapKind::Folder), MAX_GAPS_LISTED as u64 + 5);
        let listed = log.into_listed();
        assert_eq!(listed.len(), MAX_GAPS_LISTED + 1);
        assert_eq!(listed.last().unwrap().reason, format!("bad{}", "x".repeat(197)));
    }

    #[test]
    fn a_cut_gap_list_says_so() {
        let gap = |kind| Gap { kind, path: "a".into(), reason: "no".into() };
        let counts = Counts { folders_failed: 1, failed: 3214, ..Default::default() };
        let gaps = [gap(GapKind::Folder), gap(GapKind::Unreadable)];
        let note = "Files that could not be read: the first 1 of 3,214 are listed.";
        assert_eq!(cut_notes(&counts, &gaps).collect::<Vec<_>>(), [note]);
    }

    #[test]
    #[cfg(windows)]
    fn online_only_files_are_not_opened_unless_asked() {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Storage::FileSystem::{FILE_ATTRIBUTE_OFFLINE, SetFileAttributesW};
        let go_offline = |path: &Path| {
            let wide: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
            // SAFETY: `wide` is NUL-terminated and outlives the call.
            assert_ne!(unsafe { SetFileAttributesW(wide.as_ptr(), FILE_ATTRIBUTE_OFFLINE) }, 0);
        };
        let dir = folder(&[("cached.txt", "valve"), ("new valve.txt", "a valve")]);
        let store = tempfile::tempdir().unwrap();
        let index = Index::open(&store.path().join("i.redb"), u64::MAX).unwrap();
        // Index one file while it is still on disk; the attribute leaves size and date alone.
        let only_cached = ScanOptions { max_size: Some(5), ..Default::default() };
        run(Options { scan: only_cached, index: Some(index.clone()), ..options(dir.path(), "valve", true) });
        std::fs::write(dir.path().join("big valve.txt"), "valve ".repeat(100)).unwrap();
        for name in ["cached.txt", "new valve.txt", "big valve.txt"] {
            go_offline(&dir.path().join(name));
        }
        let search = |index: Option<Arc<Index>>, read_online| {
            run(Options { index, read_online, max_content: 100, ..options(dir.path(), "valve", true) })
        };

        let without = search(None, false);
        assert_eq!(names(&without), ["big valve.txt", "new valve.txt"], "found by name");
        assert!(without.results.iter().all(|m| m.kind == Kind::Name));
        let c = &without.counts;
        assert_eq!((c.read, c.online_only, c.too_large, c.failed), (0, 2, 1, 0));
        assert_eq!(c.gaps(), ["1 file was too large to search inside", "2 online-only files were not read"]);
        let listed: Vec<_> = without.gaps.iter().filter(|g| g.kind == GapKind::OnlineOnly).map(|g| g.path.clone()).collect();
        assert_eq!(listed, [dir.path().join("cached.txt"), dir.path().join("new valve.txt")]);

        let indexed = search(Some(index), false);
        assert_eq!(names(&indexed), ["big valve.txt", "cached.txt", "new valve.txt"]);
        assert_eq!((indexed.counts.read, indexed.counts.online_only, indexed.counts.too_large), (1, 1, 1));

        let asked = search(None, true);
        assert_eq!((asked.counts.read, asked.counts.online_only, asked.counts.too_large), (2, 0, 1));
        assert_eq!(names(&asked), ["big valve.txt", "cached.txt", "new valve.txt"]);
    }

    #[test]
    fn cancelling_returns_what_was_found() {
        let files: Vec<_> = (0..500).map(|i| (format!("pump {i}.txt"), "pump")).collect();
        let files: Vec<_> = files.iter().map(|(name, text)| (name.as_str(), *text)).collect();
        let dir = folder(&files);
        let cancel = Arc::new(AtomicBool::new(false));
        let outcome = run_search(Options { readers: 1, ..options(dir.path(), "pump", true) }, cancel.clone(), &mut |event| {
            if let Event::Found(_) = event { cancel.store(true, Ordering::Relaxed) }
        });
        assert!(outcome.cancelled);
        assert!(outcome.counts.read < 500);
        assert_eq!(outcome.results.len(), 500, "unread files still match by name");
        let outcome = run_search(options(dir.path(), "pump", true), Arc::new(AtomicBool::new(true)), &mut |_| {});
        assert!(outcome.cancelled && outcome.results.is_empty());
    }

    #[test]
    fn index_gives_the_same_results_and_notices_changes() {
        let dir = folder(&[("a.txt", "one\nthe valve"), ("b.txt", "nothing"), ("empty.txt", ""), ("bad.pdf", "x")]);
        let store = tempfile::tempdir().unwrap();
        let index = Index::open(&store.path().join("i.redb"), u64::MAX).unwrap();
        let search = || {
            let outcome = run(Options { index: Some(index.clone()), ..options(dir.path(), "valve", true) });
            let found: Vec<_> = outcome.results.iter().map(|m| (m.file_name(), m.location.clone(), m.score)).collect();
            (found, outcome.counts.read, outcome.counts.no_text, outcome.counts.failed)
        };
        let first = search();
        assert_eq!(first, (vec![("a.txt".into(), "line 2".into(), 15.0)], 2, 1, 1));
        assert_eq!(search(), first);
        std::fs::write(dir.path().join("b.txt"), "a valve now").unwrap();
        assert_eq!(search().0.len(), 2);
    }
}
