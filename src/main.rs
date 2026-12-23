//! Command-line front end.
use anyhow::{Result, bail};
use clap::Parser;
use drive_search::engine::{self, Event, Options, Outcome};
use drive_search::index::{self, Index};
use drive_search::query::{Strictness, parse_queries};
use drive_search::scanner::ScanOptions;
use drive_search::{export, logging};
use std::collections::HashSet;
use std::io::{IsTerminal, Write};
use std::path::PathBuf;
use std::process::ExitCode;

const MB: f64 = 1024.0 * 1024.0;

/// Search folders by file name and, optionally, by file content.
#[derive(Parser)]
#[command(name = "drive-search", version)]
struct Args {
    /// Words that must all be found. Use "double quotes" for a phrase and ; between
    /// separate searches. In PowerShell wrap it in single quotes: 'valve "shut off"'
    #[arg(required_unless_present = "clear_index")]
    query: Option<String>,
    /// Folder to search; repeat for several [default: current folder]
    #[arg(long)]
    root: Vec<PathBuf>,
    /// Only these extensions, e.g. pdf,docx
    #[arg(long, value_delimiter = ',')]
    ext: Vec<String>,
    /// Search inside files too
    #[arg(long)]
    content: bool,
    /// Treat upper and lower case as different
    #[arg(long)]
    case_sensitive: bool,
    /// How precisely words must match
    #[arg(long, value_enum, default_value_t, ignore_case = true)]
    strictness: Strictness,
    /// Ignore files larger than this many MB altogether [default: no limit]
    #[arg(long, value_parser = megabytes)]
    max_size: Option<f64>,
    /// Do not look inside files larger than this many MB
    #[arg(long, value_parser = megabytes, default_value_t = engine::DEFAULT_MAX_CONTENT_MB as f64)]
    max_content_size: f64,
    /// Download and read online-only files, such as OneDrive placeholders
    #[arg(long)]
    read_online: bool,
    /// Threads that read files
    #[arg(long, default_value_t = engine::DEFAULT_READERS)]
    workers: usize,
    /// Threads that list folders [default: chosen by drive type]
    #[arg(long)]
    scan_workers: Option<usize>,
    /// Write the results to a .csv or .xlsx file
    #[arg(long)]
    output: Option<PathBuf>,
    /// Keep the best N results per search; 0 keeps all
    #[arg(long, default_value_t = 100)]
    top: usize,
    /// Reuse text saved by earlier searches (with --content)
    #[arg(long)]
    index: bool,
    /// Clear the index before searching (implies --index)
    #[arg(long)]
    rebuild_index: bool,
    /// Delete the index and exit
    #[arg(long)]
    clear_index: bool,
    /// Index file [default: %LOCALAPPDATA%\drive_search]
    #[arg(long)]
    index_path: Option<PathBuf>,
    /// Limit the index to this many MB
    #[arg(long, value_parser = megabytes, default_value_t = index::DEFAULT_MAX_BYTES as f64 / MB)]
    index_max_size: f64,
    /// Log every skipped folder and list what was not searched (the first 1,000 of each kind)
    #[arg(long)]
    verbose: bool,
    /// Accepted for old scripts; has no effect
    #[arg(long, hide = true)]
    processes: Option<usize>,
}

fn megabytes(text: &str) -> Result<f64, String> {
    let value: f64 = text.parse().map_err(|_| "not a number".to_owned())?;
    if value.is_finite() && value >= 0.0 { Ok(value) } else { Err("must be 0 or more".into()) }
}

fn bytes(megabytes: f64) -> u64 {
    (megabytes * MB) as u64
}

fn run(args: Args) -> Result<()> {
    let index_path = args.index_path.unwrap_or_else(index::default_path);
    if args.clear_index || args.rebuild_index {
        index::clear(&index_path)?;
    }
    if args.clear_index {
        eprintln!("Index cleared.");
        return Ok(());
    }
    if let Some(output) = &args.output {
        export::check_type(output)?;
    }
    let roots = if args.root.is_empty() { vec![std::env::current_dir()?] } else { args.root };
    if let Some(bad) = roots.iter().find(|r| !r.is_dir()) {
        bail!("Not a folder that can be opened: {}", bad.display());
    }
    let queries = parse_queries(&args.query.unwrap_or_default(), args.case_sensitive, args.strictness)?;
    if queries.is_empty() {
        bail!("Enter something to search for.");
    }
    let extensions: HashSet<String> = args
        .ext
        .iter()
        .map(|e| e.trim().trim_start_matches('.').to_lowercase())
        .filter(|e| !e.is_empty())
        .map(|e| format!(".{e}"))
        .collect();
    let index = if args.content && (args.index || args.rebuild_index) {
        Index::open(&index_path, bytes(args.index_max_size))
            .inspect_err(|error| log::warn!("Searching without the index: {error}"))
            .ok()
    } else {
        None
    };

    let options = Options {
        roots,
        queries,
        scan: ScanOptions {
            extensions: (!extensions.is_empty()).then_some(extensions),
            max_size: args.max_size.map(bytes),
            threads: args.scan_workers,
        },
        content: args.content,
        max_content: bytes(args.max_content_size),
        readers: args.workers,
        top: args.top,
        index,
        read_online: args.read_online,
    };
    let show_progress = std::io::stderr().is_terminal();
    let outcome = engine::run_search(options, Default::default(), &mut |event| {
        if let (true, Event::Progress { scanned, read, to_read, .. }) = (show_progress, event) {
            eprint!("\r{scanned} files scanned, {read}/{to_read} read ");
        }
    });
    if show_progress {
        eprintln!();
    }
    match print_results(&outcome, args.verbose) {
        // The reader of a pipe may stop early, as `| Select-Object -First 5` does.
        Err(error) if error.kind() != std::io::ErrorKind::BrokenPipe => return Err(error.into()),
        _ => {}
    }
    if let Some(output) = &args.output {
        export::export(&outcome.results, &outcome.gaps, &outcome.counts, output)?;
        eprintln!("Wrote {} result(s) to {}", outcome.results.len(), output.display());
    }
    Ok(())
}

fn print_results(outcome: &Outcome, verbose: bool) -> std::io::Result<()> {
    let mut out = std::io::stdout().lock();
    for (i, m) in outcome.results.iter().enumerate() {
        writeln!(out, "{:>4}  {:>3.0}  {}", i + 1, m.score, m.path.display())?;
        writeln!(out, "           {} | {} | {}", m.modified_text(), m.location, m.snippet)?;
    }
    match (outcome.results.len(), outcome.matched) {
        (0, _) => writeln!(out, "No matches found.")?,
        (shown, all) if shown < all => writeln!(out, "Showing the best {shown} of {all} results.")?,
        (shown, _) => writeln!(out, "{shown} result(s).")?,
    }
    for gap in outcome.counts.gaps() {
        eprintln!("Note: {gap}.");
    }
    if verbose {
        for gap in &outcome.gaps {
            eprintln!("{}: {}: {}", gap.kind.label(), gap.path.display(), gap.reason);
        }
        for note in engine::cut_notes(&outcome.counts, &outcome.gaps) {
            eprintln!("Note: {note}");
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let args = Args::parse();
    logging::to_stderr(if args.verbose { log::LevelFilter::Debug } else { log::LevelFilter::Warn });
    match run(args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("Error: {error:#}");
            ExitCode::from(2)
        }
    }
}
