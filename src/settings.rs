//! What the desktop app remembers between runs, in `settings.json`.
//! A missing or damaged file means defaults; it is never an error.
use crate::engine::DEFAULT_MAX_CONTENT_MB;
use crate::index;
use crate::query::Strictness;
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};

pub const MAX_RECENT: usize = 20;

/// Every field has a default, so files from older and newer versions load.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub folders: Vec<String>,
    /// Search inside files.
    pub content: bool,
    /// Largest file to search inside, in MB.
    pub max_content_mb: u64,
    pub use_index: bool,
    /// Download and read online-only files, such as OneDrive placeholders.
    pub read_online: bool,
    pub case_sensitive: bool,
    /// The name of a [`Strictness`], for example "Balanced".
    pub strictness: String,
    /// Ticked file types such as ".pdf"; none means all.
    pub file_types: Vec<String>,
    /// Search texts, newest first.
    pub recent: Vec<String>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            folders: Vec::new(),
            content: false,
            max_content_mb: DEFAULT_MAX_CONTENT_MB,
            use_index: false,
            read_online: false,
            case_sensitive: false,
            strictness: format!("{:?}", Strictness::default()),
            file_types: Vec::new(),
            recent: Vec::new(),
        }
    }
}

impl Settings {
    /// The saved strictness, or the default if the name is not known.
    pub fn strictness(&self) -> Strictness {
        Strictness::ALL.into_iter().find(|s| format!("{s:?}") == self.strictness).unwrap_or_default()
    }

    /// Put a search first in the recent list, without repeats.
    pub fn add_recent(&mut self, query: &str) {
        self.recent.insert(0, query.to_owned());
        self.tidy();
    }

    fn tidy(&mut self) {
        let mut seen = HashSet::new();
        self.recent = std::mem::take(&mut self.recent)
            .into_iter()
            .map(|query| query.trim().to_owned())
            .filter(|query| !query.is_empty() && seen.insert(query.clone()))
            .take(MAX_RECENT)
            .collect();
        self.folders.retain(|folder| !folder.is_empty());
    }
}

pub fn default_path() -> PathBuf {
    index::data_dir().join("settings.json")
}

pub fn load(path: &Path) -> Settings {
    let read = std::fs::read(path).map_err(anyhow::Error::from);
    let mut settings: Settings = match read.and_then(|bytes| Ok(serde_json::from_slice(&bytes)?)) {
        Ok(settings) => settings,
        Err(error) => {
            if error.downcast_ref::<std::io::Error>().is_some_and(|e| e.kind() == ErrorKind::NotFound) {
                log::info!("No saved settings; using the defaults");
            } else {
                log::warn!("Using default settings, as {} cannot be read: {error}", path.display());
            }
            Settings::default()
        }
    };
    settings.tidy();
    settings
}

/// Write a temporary file and rename it over the old one, so a crash cannot leave half a file.
pub fn save(path: &Path, settings: &Settings) -> Result<()> {
    let json = serde_json::to_vec_pretty(settings)?;
    // One name per process, so two copies of the app cannot write into each other's file.
    let temporary = path.with_extension(format!("{}.tmp", std::process::id()));
    let write = || -> std::io::Result<()> {
        if let Some(folder) = path.parent() {
            std::fs::create_dir_all(folder)?;
        }
        let mut file = std::fs::File::create(&temporary)?;
        file.write_all(&json)?;
        file.sync_all()?;
        drop(file);
        std::fs::rename(&temporary, path)
    };
    write()
        .inspect_err(|_| {
            let _ = std::fs::remove_file(&temporary);
        })
        .with_context(|| format!("Could not save {}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saves_and_loads_and_replaces() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("new").join("settings.json");
        assert_eq!(load(&path), Settings::default());
        let mut settings = Settings {
            folders: vec![r"C:\a, b".into(), r"\\server\share".into()],
            content: true,
            max_content_mb: 50,
            use_index: true,
            read_online: true,
            case_sensitive: true,
            strictness: "Exact".into(),
            file_types: vec![".pdf".into()],
            recent: vec!["valve".into()],
        };
        save(&path, &settings).unwrap();
        assert_eq!(load(&path), settings);
        assert_eq!(load(&path).strictness(), Strictness::Exact);
        settings.content = false;
        save(&path, &settings).unwrap();
        assert_eq!(load(&path), settings);
        assert_eq!(std::fs::read_dir(path.parent().unwrap()).unwrap().count(), 1, "no temporary file is left");
    }

    #[test]
    fn damaged_older_and_newer_files() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("settings.json");
        for damaged in ["", "{\"folders\": [\"C:", "[1, 2]", "{\"content\": \"yes\"}"] {
            std::fs::write(&path, damaged).unwrap();
            assert_eq!(load(&path), Settings::default(), "{damaged}");
        }
        std::fs::write(&path, r#"{"folders": ["C:\\a"], "strictness": "Fuzzy", "added_later": 1}"#).unwrap();
        let settings = load(&path);
        assert_eq!(settings, Settings { folders: vec![r"C:\a".into()], strictness: "Fuzzy".into(), ..Default::default() });
        assert_eq!(settings.strictness(), Strictness::Balanced);
    }

    #[test]
    fn recent_searches_are_newest_first_without_repeats() {
        let mut settings = Settings::default();
        for i in 0..25 {
            settings.add_recent(&format!("search {i}"));
        }
        settings.add_recent(" search 10 ");
        assert_eq!(settings.recent.len(), MAX_RECENT);
        assert_eq!(&settings.recent[..3], ["search 10", "search 24", "search 23"]);
        assert_eq!(settings.recent.iter().filter(|q| *q == "search 10").count(), 1);
    }
}
