//! Drive Search engine: scan -> match names -> read contents -> rank.
//! The CLI (`main.rs`) and the desktop app (`bin/drive-search-gui.rs`) are thin
//! front ends over [`engine::run_search`].
pub mod engine;
pub mod export;
pub mod extract;
pub mod filetypes;
pub mod index;
pub mod logging;
pub mod matching;
pub mod query;
pub mod rank;
pub mod scanner;
pub mod settings;
