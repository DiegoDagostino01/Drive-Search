//! Directory walking: a pool of threads lists folders so the latency of network
//! drives overlaps. Files arrive in per-directory batches through a bounded queue.
use crate::engine::{GapKind, GapLog};
use crossbeam_channel::{Receiver, Sender, bounded};
use std::collections::HashSet;
use std::ffi::OsString;
use std::fmt::Display;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime};

/// Compared without case.
const SKIP_DIRS: [&str; 8] =
    [".git", "node_modules", "__pycache__", "$recycle.bin", "system volume information", "appdata", ".venv", "venv"];
/// Lock files Office leaves beside open documents.
const SKIP_PREFIX: &str = "~$";
const NETWORK_THREADS: usize = 24;
/// Fastest of 1, 2, 4, 8 and 16 on `C:\Windows`.
const LOCAL_THREADS: usize = 8;
const QUEUED_BATCHES: usize = 64;
const SLOW_LISTING: Duration = Duration::from_secs(2);

#[derive(Debug)]
pub struct FoundFile {
    pub name: OsString,
    pub size: u64,
    pub modified: SystemTime,
    /// A placeholder, as OneDrive leaves: opening it would download it.
    pub online_only: bool,
}

#[derive(Debug)]
pub struct Batch {
    pub dir: PathBuf,
    pub files: Vec<FoundFile>,
}

#[derive(Clone, Debug, Default)]
pub struct ScanOptions {
    /// Lower-case extensions including the dot; `None` accepts every file.
    pub extensions: Option<HashSet<String>>,
    pub max_size: Option<u64>,
    /// `None` picks a value that suits the drive.
    pub threads: Option<usize>,
}

struct Shared {
    options: ScanOptions,
    cancel: Arc<AtomicBool>,
    gaps: Arc<Mutex<GapLog>>,
    /// Folders still to list, and how many threads are listing one now.
    work: Mutex<(Vec<PathBuf>, usize)>,
    changed: Condvar,
}

impl Shared {
    fn missed(&self, kind: GapKind, path: &Path, reason: impl Display) {
        log::info!("Not searched: {}: {reason}", path.display());
        self.gaps.lock().unwrap().add(kind, path, reason);
    }
}

/// Start walking `roots`. The channel closes when the walk is complete; dropping
/// the receiver or setting `cancel` stops it. `gaps` receives the folders and
/// files that could not be listed.
pub fn scan(roots: &[PathBuf], options: ScanOptions, cancel: Arc<AtomicBool>, gaps: Arc<Mutex<GapLog>>) -> Receiver<Batch> {
    let roots = dedupe_roots(roots);
    let automatic = roots.iter().map(|r| if is_local(r) { LOCAL_THREADS } else { NETWORK_THREADS }).max();
    let threads = options.threads.or(automatic).unwrap_or(1).max(1);
    let (sender, receiver) = bounded(QUEUED_BATCHES);
    let shared = Arc::new(Shared { options, cancel, gaps, work: Mutex::new((roots, 0)), changed: Condvar::new() });
    for i in 0..threads {
        let (shared, sender) = (shared.clone(), sender.clone());
        let thread = std::thread::Builder::new().name(format!("scan-{i}"));
        thread.spawn(move || walk(&shared, &sender)).expect("cannot start a scan thread");
    }
    receiver
}

fn walk(shared: &Shared, sender: &Sender<Batch>) {
    let mut work = shared.work.lock().unwrap();
    loop {
        if shared.cancel.load(Ordering::Relaxed) {
            work.0.clear();
        }
        let Some(dir) = work.0.pop() else {
            if work.1 == 0 {
                shared.changed.notify_all();
                return;
            }
            work = shared.changed.wait(work).unwrap();
            continue;
        };
        work.1 += 1;
        drop(work);

        let mut folders = Vec::new();
        let files = list(&dir, shared, &mut folders);
        if !files.is_empty() && sender.send(Batch { dir, files }).is_err() {
            shared.cancel.store(true, Ordering::Relaxed);
        }

        work = shared.work.lock().unwrap();
        work.0.append(&mut folders);
        work.1 -= 1;
        shared.changed.notify_all();
    }
}

fn list(dir: &Path, shared: &Shared, folders: &mut Vec<PathBuf>) -> Vec<FoundFile> {
    let started = Instant::now();
    let mut files = Vec::new();
    let entries = match std::fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(error) => {
            shared.missed(GapKind::Folder, dir, error);
            return files;
        }
    };
    for entry in entries {
        let entry = match entry {
            Ok(entry) => entry,
            Err(error) => {
                // The listing broke off part-way, for example a dropped connection.
                log::warn!("Listing of {} is incomplete: {error}", dir.display());
                shared.missed(GapKind::Folder, dir, format_args!("only partly listed: {error}"));
                break;
            }
        };
        // On Windows the type and metadata come from the listing itself, not a new request.
        // Links and junctions are neither file nor folder here, so loops are impossible.
        let kind = match entry.file_type() {
            Ok(kind) => kind,
            Err(error) => {
                shared.missed(GapKind::Unreadable, &entry.path(), error);
                continue;
            }
        };
        let name = entry.file_name();
        let text = name.to_string_lossy();
        if kind.is_dir() {
            if !SKIP_DIRS.contains(&text.to_lowercase().as_str()) {
                folders.push(entry.path());
            }
            continue;
        }
        let wanted = shared.options.extensions.as_ref().is_none_or(|wanted| accepts(&text, wanted));
        if !kind.is_file() || text.starts_with(SKIP_PREFIX) || !wanted {
            continue;
        }
        let data = match entry.metadata() {
            Ok(data) => data,
            Err(error) => {
                shared.missed(GapKind::Unreadable, &entry.path(), error);
                continue;
            }
        };
        if shared.options.max_size.is_none_or(|max| data.len() <= max) {
            let modified = data.modified().unwrap_or(SystemTime::UNIX_EPOCH);
            files.push(FoundFile { size: data.len(), modified, online_only: online_only(&data), name });
        }
    }
    if started.elapsed() >= SLOW_LISTING {
        log::warn!("Slow folder listing ({:.1}s): {}", started.elapsed().as_secs_f32(), dir.display());
    }
    files
}

#[cfg(windows)]
fn online_only(data: &std::fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    has_online_attribute(data.file_attributes())
}

#[cfg(not(windows))]
fn online_only(_: &std::fs::Metadata) -> bool {
    false
}

/// Whether Windows file attributes say the contents are not on this disk.
#[cfg(any(windows, test))]
fn has_online_attribute(attributes: u32) -> bool {
    const OFFLINE: u32 = 0x1000;
    const RECALL_ON_OPEN: u32 = 0x4_0000;
    const RECALL_ON_DATA_ACCESS: u32 = 0x40_0000;
    attributes & (OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS) != 0
}

/// Extension test that also sees through Creo version numbers (`bracket.prt.3`).
fn accepts(name: &str, wanted: &HashSet<String>) -> bool {
    let suffix = |name: &str| name.rfind('.').filter(|i| *i > 0).map(|i| name[i..].to_lowercase());
    let Some(last) = suffix(name) else { return false };
    let is_version = last.len() > 1 && last[1..].bytes().all(|b| b.is_ascii_digit());
    wanted.contains(&last)
        || (is_version && suffix(&name[..name.len() - last.len()]).is_some_and(|base| wanted.contains(&base)))
}

/// Make roots absolute and drop any that repeat or sit inside another.
fn dedupe_roots(roots: &[PathBuf]) -> Vec<PathBuf> {
    let absolute = |p: &PathBuf| std::path::absolute(p).unwrap_or_else(|_| p.clone());
    let keyed: Vec<(PathBuf, PathBuf)> =
        roots.iter().map(absolute).map(|p| (PathBuf::from(p.to_string_lossy().to_lowercase()), p)).collect();
    let covered = |i: usize| {
        let key = &keyed[i].0;
        keyed.iter().enumerate().any(|(j, (other, _))| j != i && key.starts_with(other) && (key != other || j < i))
    };
    (0..keyed.len()).filter(|i| !covered(*i)).map(|i| keyed[i].1.clone()).collect()
}

#[cfg(windows)]
fn is_local(root: &Path) -> bool {
    use std::path::{Component, Prefix};
    use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;
    const DRIVE_FIXED: u32 = 3;
    match root.components().next() {
        Some(Component::Prefix(prefix)) => match prefix.kind() {
            Prefix::Disk(letter) | Prefix::VerbatimDisk(letter) => {
                let drive = [letter as u16, b':' as u16, b'\\' as u16, 0];
                // SAFETY: `drive` is a NUL-terminated UTF-16 string that outlives the call.
                unsafe { GetDriveTypeW(drive.as_ptr()) == DRIVE_FIXED }
            }
            _ => false,
        },
        _ => false,
    }
}

#[cfg(not(windows))]
fn is_local(_: &Path) -> bool {
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(root: &Path, options: ScanOptions) -> Vec<String> {
        let batches = scan(&[root.to_owned()], options, Default::default(), Default::default());
        let mut names: Vec<_> = batches.iter().flat_map(|b| b.files).map(|f| f.name.into_string().unwrap()).collect();
        names.sort();
        names
    }

    #[test]
    fn walks_everything_except_junk() {
        let dir = tempfile::tempdir().unwrap();
        let mut deep = dir.path().to_owned();
        for level in 0..40 {
            deep.push(format!("a long folder name, level {level}")); // well past 260 characters
        }
        for folder in [deep.clone(), dir.path().join("Node_Modules"), dir.path().join("docs")] {
            std::fs::create_dir_all(folder).unwrap();
        }
        for file in ["Node_Modules/no.txt", "docs/~$lock.docx", "docs/big.txt", "docs/b.txt"] {
            std::fs::write(dir.path().join(file), "x").unwrap();
        }
        std::fs::write(dir.path().join("docs/big.txt"), [0; 5000]).unwrap();
        std::fs::write(deep.join("deep.txt"), "x").unwrap();

        assert_eq!(names(dir.path(), ScanOptions::default()), ["b.txt", "big.txt", "deep.txt"]);
        let small = ScanOptions { max_size: Some(1000), threads: Some(8), ..Default::default() };
        assert_eq!(names(dir.path(), small), ["b.txt", "deep.txt"]);
    }

    #[test]
    fn extension_filter_understands_creo_versions() {
        let wanted: HashSet<String> = [".prt".to_owned(), ".asm".to_owned()].into();
        for name in ["a.prt", "A.PRT", "bracket.prt.3", "housing.asm.12"] {
            assert!(accepts(name, &wanted), "{name}");
        }
        for name in ["notes.txt.1", "a.txt", "prt", ".prt", "a.prt.x3"] {
            assert!(!accepts(name, &wanted), "{name}");
        }
    }

    #[test]
    #[cfg(windows)]
    fn overlapping_roots_are_scanned_once() {
        let check = |roots: &[&str], kept: &[&str]| {
            let roots: Vec<PathBuf> = roots.iter().map(PathBuf::from).collect();
            assert_eq!(dedupe_roots(&roots), kept.iter().map(PathBuf::from).collect::<Vec<_>>());
        };
        check(&[r"C:\x", r"C:\"], &[r"C:\"]);
        check(&[r"C:\foo", r"C:\foobar"], &[r"C:\foo", r"C:\foobar"]);
        check(&[r"C:\Data", r"c:\data"], &[r"C:\Data"]);
        check(&[r"\\server\share\sub", r"\\server\share"], &[r"\\server\share"]);
    }

    #[test]
    fn unreadable_folders_are_counted() {
        let gaps = Arc::new(Mutex::new(GapLog::default()));
        let batches = scan(&["definitely/not/here".into()], ScanOptions::default(), Default::default(), gaps.clone());
        assert_eq!(batches.iter().count(), 0);
        assert_eq!(gaps.lock().unwrap().count(GapKind::Folder), 1);
    }

    #[test]
    fn placeholder_attributes_mean_online_only() {
        // Offline, recall on open, recall on data access (a OneDrive file also sparse and a link).
        for attributes in [0x1000, 0x4_0000, 0x40_0000, 0x40_0620] {
            assert!(has_online_attribute(attributes), "{attributes:#x}");
        }
        // Normal, archive, read-only and hidden, and "pinned" files that are kept on disk.
        for attributes in [0x80, 0x20, 0x3, 0x8_0020] {
            assert!(!has_online_attribute(attributes), "{attributes:#x}");
        }
    }
}
