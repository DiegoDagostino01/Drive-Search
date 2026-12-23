//! Minimal logger: this app's messages, to stderr or to a file.
use std::fs::File;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

const MAX_LOG: u64 = 2_000_000;

struct Logger(Mutex<Box<dyn Write + Send>>);

impl log::Log for Logger {
    fn enabled(&self, metadata: &log::Metadata) -> bool {
        // Parser libraries comment on every odd document; leave them out.
        metadata.target().starts_with("drive_search")
    }

    fn log(&self, record: &log::Record) {
        if self.enabled(record.metadata()) {
            let time = chrono::Local::now().format("%Y-%m-%d %H:%M:%S");
            let _ = writeln!(self.0.lock().unwrap(), "{time} {:<5} {}", record.level(), record.args());
        }
    }

    fn flush(&self) {}
}

fn init(output: Box<dyn Write + Send>, level: log::LevelFilter) {
    if log::set_boxed_logger(Box::new(Logger(Mutex::new(output)))).is_ok() {
        log::set_max_level(level);
    }
    // A parser crash is caught and reported per file, so one line is enough.
    std::panic::set_hook(Box::new(|info| log::error!("{info}")));
}

pub fn to_stderr(level: log::LevelFilter) {
    init(Box::new(std::io::stderr()), level);
}

/// Log to `dir`, keeping one older file. Returns the log's path.
pub fn to_file(dir: &Path) -> std::io::Result<PathBuf> {
    std::fs::create_dir_all(dir)?;
    let path = dir.join("drive_search.log");
    if path.metadata().is_ok_and(|m| m.len() > MAX_LOG) {
        let _ = std::fs::rename(&path, dir.join("drive_search.old.log"));
    }
    init(Box::new(File::options().create(true).append(true).open(&path)?), log::LevelFilter::Info);
    Ok(path)
}
