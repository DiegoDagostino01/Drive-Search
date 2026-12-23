//! Optional cache of extracted text, so repeat searches skip unchanged files.
//! Any failure turns the index off for that search; it never fails the search.
use crate::extract::{self, Segment};
use anyhow::{Result, anyhow};
use redb::{Database, ReadableDatabase, ReadableTable, ReadableTableMetadata, TableDefinition};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, Weak};
use std::time::SystemTime;

pub const DEFAULT_MAX_BYTES: u64 = 2 * 1024 * 1024 * 1024;
/// Documents whose text is larger than this are not cached.
const MAX_DECODED: usize = 64 * 1024 * 1024;
const FLUSH_BYTES: usize = 16 * 1024 * 1024;
const FLUSH_COUNT: usize = 512;
const DB_MEMORY: usize = 64 * 1024 * 1024;

/// Path -> (size, modified time, compressed segments).
const DOCS: TableDefinition<&str, (u64, u64, &[u8])> = TableDefinition::new("docs");
/// Path -> (last used, stored bytes).
const USED: TableDefinition<&str, (u64, u64)> = TableDefinition::new("used");

#[derive(Default)]
struct Pending {
    docs: HashMap<String, (u64, u64, Vec<u8>)>,
    /// Cached documents that were used: path and stored bytes.
    used: HashMap<String, u64>,
    bytes: usize,
}

pub struct Index {
    db: Database,
    max_bytes: u64,
    pending: Mutex<Pending>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Stats {
    pub files: u64,
    pub bytes: u64,
}

/// Indexes open in this process, so several windows can share one.
static OPEN: LazyLock<Mutex<HashMap<PathBuf, Weak<Index>>>> = LazyLock::new(Default::default);

pub fn default_path() -> PathBuf {
    data_dir().join(format!("content_index_v{}.redb", extract::VERSION))
}

pub fn data_dir() -> PathBuf {
    let base = std::env::var_os("LOCALAPPDATA").map_or_else(std::env::temp_dir, PathBuf::from);
    base.join("drive_search")
}

fn nanos(time: SystemTime) -> u64 {
    time.duration_since(SystemTime::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64)
}

fn key(path: &Path) -> String {
    path.to_string_lossy().to_lowercase()
}

fn encode(segments: &[Segment]) -> Option<Vec<u8>> {
    let mut raw = Vec::new();
    for s in segments {
        raw.extend((s.text.len() as u32).to_le_bytes());
        raw.extend((s.location.len() as u32).to_le_bytes());
        raw.extend(s.row.unwrap_or(0).to_le_bytes()); // real rows start at 1
        raw.push(s.joined_row.into());
        raw.extend(s.text.as_bytes());
        raw.extend(s.location.as_bytes());
        if raw.len() > MAX_DECODED {
            return None;
        }
    }
    let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::fast());
    encoder.write_all(&raw).ok()?;
    encoder.finish().ok()
}

/// `None` if the data is damaged; the file is then simply read again.
fn decode(blob: &[u8]) -> Option<Vec<Segment>> {
    let mut raw = Vec::new();
    flate2::read::ZlibDecoder::new(blob).take(MAX_DECODED as u64 + 1024).read_to_end(&mut raw).ok()?;
    let mut rest = raw.as_slice();
    let mut segments = Vec::new();
    while !rest.is_empty() {
        let mut number = || -> Option<u32> {
            let (head, tail) = rest.split_first_chunk::<4>()?;
            rest = tail;
            Some(u32::from_le_bytes(*head))
        };
        let (text_len, location_len, row) = (number()? as usize, number()? as usize, number()?);
        let (joined, tail) = rest.split_first()?;
        let (text, tail) = tail.split_at_checked(text_len)?;
        let (location, tail) = tail.split_at_checked(location_len)?;
        rest = tail;
        segments.push(Segment {
            text: String::from_utf8(text.to_vec()).ok()?,
            location: String::from_utf8(location.to_vec()).ok()?,
            row: (row > 0).then_some(row),
            joined_row: *joined == 1,
        });
    }
    Some(segments)
}

impl Index {
    /// Open the index at `path`, creating it if needed.
    pub fn open(path: &Path, max_bytes: u64) -> Result<Arc<Self>> {
        let path = std::path::absolute(path)?;
        let mut open = OPEN.lock().unwrap();
        if let Some(index) = open.get(&path).and_then(Weak::upgrade) {
            return Ok(index);
        }
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let db = Database::builder().set_cache_size(DB_MEMORY).create(&path).map_err(|error| match error {
            redb::DatabaseError::DatabaseAlreadyOpen => anyhow!("the index is in use by another Drive Search"),
            error => anyhow!("{error}. Clearing the index usually fixes this"),
        })?;
        let write = db.begin_write()?;
        write.open_table(DOCS)?;
        write.open_table(USED)?;
        write.commit()?;
        let index = Arc::new(Self { db, max_bytes, pending: Default::default() });
        open.insert(path, Arc::downgrade(&index));
        Ok(index)
    }

    /// Cached text, if the file is unchanged since it was stored.
    pub fn get(&self, path: &Path, size: u64, modified: SystemTime) -> Option<Vec<Segment>> {
        let key = key(path);
        let read = || -> Result<Option<(Vec<Segment>, u64)>, redb::Error> {
            let table = self.db.begin_read()?.open_table(DOCS)?;
            let Some(row) = table.get(key.as_str())? else { return Ok(None) };
            let (cached_size, cached_time, blob) = row.value();
            if (cached_size, cached_time) != (size, nanos(modified)) {
                return Ok(None);
            }
            Ok(decode(blob).map(|segments| (segments, blob.len() as u64)))
        };
        let (segments, stored) = read().unwrap_or_else(|error| { log::warn!("Content index: {error}"); None })?;
        self.pending.lock().unwrap().used.insert(key, stored);
        Some(segments)
    }

    /// Store a file's complete text. Written to disk in batches; see [`Index::flush`].
    pub fn put(&self, path: &Path, size: u64, modified: SystemTime, segments: &[Segment]) {
        let Some(blob) = encode(segments) else { return };
        let mut pending = self.pending.lock().unwrap();
        pending.bytes += blob.len();
        pending.docs.insert(key(path), (size, nanos(modified), blob));
        let full = pending.bytes >= FLUSH_BYTES || pending.docs.len() >= FLUSH_COUNT;
        drop(pending);
        if full {
            self.flush();
        }
    }

    pub fn flush(&self) {
        let pending = std::mem::take(&mut *self.pending.lock().unwrap());
        if pending.docs.is_empty() && pending.used.is_empty() {
            return;
        }
        if let Err(error) = self.write(&pending) {
            log::warn!("Could not update the content index: {error}");
        }
    }

    fn write(&self, pending: &Pending) -> Result<(), redb::Error> {
        let now = nanos(SystemTime::now());
        let write = self.db.begin_write()?;
        {
            let mut docs = write.open_table(DOCS)?;
            let mut used = write.open_table(USED)?;
            for (path, stored) in &pending.used {
                used.insert(path.as_str(), (now, *stored))?;
            }
            for (path, (size, modified, blob)) in &pending.docs {
                docs.insert(path.as_str(), (*size, *modified, blob.as_slice()))?;
                used.insert(path.as_str(), (now, blob.len() as u64))?;
            }
            let mut rows = Vec::new();
            let mut total = 0;
            for row in used.iter()? {
                let (path, value) = row?;
                let (last_used, stored) = value.value();
                total += stored;
                rows.push((last_used, stored, path.value().to_owned()));
            }
            if total > self.max_bytes {
                rows.sort();
                for (_, stored, path) in rows {
                    if total <= self.max_bytes / 10 * 9 {
                        break;
                    }
                    docs.remove(path.as_str())?;
                    used.remove(path.as_str())?;
                    total -= stored;
                }
            }
        }
        write.commit()?;
        Ok(())
    }

    fn read_stats(&self) -> Result<Stats, redb::Error> {
        let table = self.db.begin_read()?.open_table(USED)?;
        let mut stats = Stats { files: table.len()?, bytes: 0 };
        for row in table.iter()? {
            stats.bytes += row?.1.value().1;
        }
        Ok(stats)
    }
}

/// Size of the index at `path`; does not create one.
pub fn stats(path: &Path) -> Result<Stats> {
    if !path.exists() {
        return Ok(Stats::default());
    }
    Ok(Index::open(path, DEFAULT_MAX_BYTES)?.read_stats()?)
}

/// Delete the index at `path`, plus the cache left by version 1 if this is the
/// default location.
pub fn clear(path: &Path) -> Result<()> {
    let open = OPEN.lock().unwrap();
    if open.get(&std::path::absolute(path)?).is_some_and(|index| index.strong_count() > 0) {
        return Err(anyhow!("The index is in use by another search. Wait for it to finish and try again."));
    }
    let mut files = vec![path.to_owned()];
    if path == default_path() {
        files.extend(["", "-wal", "-shm"].map(|end| data_dir().join(format!("content_index.sqlite3{end}"))));
    }
    for file in files {
        match std::fs::remove_file(&file) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => {
                return Err(anyhow!("Could not delete {}: {error}", file.display()));
            }
            _ => {}
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    fn segments(text: &str) -> Vec<Segment> {
        vec![Segment::new(text, "line 1"), Segment { text: "a | b".into(), location: "row 2".into(), row: Some(2), joined_row: true }]
    }

    #[test]
    fn stores_until_the_file_changes_and_survives_reopening() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("sub/index.redb");
        let (file, time) = (Path::new(r"C:\Docs\A.txt"), SystemTime::UNIX_EPOCH + Duration::from_secs(9));
        let index = Index::open(&path, DEFAULT_MAX_BYTES).unwrap();
        index.put(file, 5, time, &segments("hello ß"));
        index.flush();
        assert!(clear(&path).is_err(), "in use");
        drop(index);

        let index = Index::open(&path, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(index.get(Path::new(r"c:\docs\a.TXT"), 5, time), Some(segments("hello ß")));
        assert_eq!(index.get(file, 6, time), None);
        assert_eq!(index.get(file, 5, time + Duration::from_nanos(100)), None);
        drop(index);
        assert_eq!(stats(&path).unwrap().files, 1);
        clear(&path).unwrap();
        assert_eq!(stats(&path).unwrap(), Stats::default());
        assert!(!path.exists());
    }

    #[test]
    fn evicts_the_least_recently_used() {
        let dir = tempfile::tempdir().unwrap();
        let size = encode(&segments("0")).unwrap().len() as u64;
        let index = Index::open(&dir.path().join("i.redb"), size * 10).unwrap();
        let file = |i: u64| PathBuf::from(format!("{i}.txt"));
        for i in 0..10 {
            index.put(&file(i), i, SystemTime::UNIX_EPOCH, &segments(&i.to_string()));
            index.flush();
        }
        assert!(index.get(&file(0), 0, SystemTime::UNIX_EPOCH).is_some());
        index.put(&file(10), 10, SystemTime::UNIX_EPOCH, &segments("x"));
        index.flush();
        assert!(index.get(&file(0), 0, SystemTime::UNIX_EPOCH).is_some(), "recently used");
        assert!(index.get(&file(1), 1, SystemTime::UNIX_EPOCH).is_none(), "oldest");
        assert!(index.get(&file(10), 10, SystemTime::UNIX_EPOCH).is_some());
    }

    #[test]
    fn damaged_data_is_an_error_or_a_miss_never_a_panic() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("i.redb");
        std::fs::write(&path, b"this is not a database, but it is long enough to look at").unwrap();
        assert!(Index::open(&path, 1).is_err());
        let blob = encode(&segments("hello")).unwrap();
        assert_eq!(decode(&blob[..blob.len() / 2]), None);
        let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::fast());
        encoder.write_all(&[255; 40]).unwrap();
        assert_eq!(decode(&encoder.finish().unwrap()), None);
    }
}
