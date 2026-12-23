//! Desktop front end. Each window runs its searches on its own thread and polls
//! that thread's messages with a timer, which also limits how often it redraws.
#![windows_subsystem = "windows"]

use anyhow::{Result, anyhow};
use drive_search::engine::{self, Counts, Event, Gap, Options, Outcome, grouped};
use drive_search::index::{self, Index};
use drive_search::query::{Strictness, parse_queries};
use drive_search::rank::Match;
use drive_search::scanner::ScanOptions;
use drive_search::settings::{self, Settings};
use drive_search::{export, filetypes, logging};
use rfd::{AsyncFileDialog, AsyncMessageDialog, MessageButtons, MessageDialog, MessageDialogResult, MessageLevel};
use slint::language::{SortOrder, TableColumn};
use slint::{CloseRequestResponse, ComponentHandle, Model, ModelRc, SharedString, StandardListViewItem, Timer, TimerMode, VecModel};
use std::cell::{Cell, RefCell};
use std::cmp::Ordering;
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{self, AtomicBool};
use std::sync::mpsc::{Receiver, TryRecvError, channel};
use std::time::{Duration, Instant};

slint::include_modules!();

const APP: &str = "Drive Search";
const TOP: usize = 1000;
const POLL: Duration = Duration::from_millis(100);
const DOUBLE_CLICK: Duration = Duration::from_millis(500);
const SIZE_LIMITS_MB: [u64; 4] = [5, 20, 50, 200];
/// Longer recent searches are shortened in the menu, not in the search box.
const MENU_CHARS: usize = 80;

type Row = ModelRc<StandardListViewItem>;

enum Message {
    Event(Event),
    /// The result, and why the index could not be used if it was asked for.
    Done(Box<Outcome>, Option<String>),
}

struct Search {
    cancel: Arc<AtomicBool>,
    messages: Receiver<Message>,
    started: Instant,
    /// When the folder walk ended, and how many files had been read by then.
    reading_since: Option<(Instant, u64)>,
}

/// A result and its place in the order the search gave, which sorting keeps.
struct Ranked {
    rank: usize,
    m: Match,
}

/// What a finished search could not look at. Each list window keeps the one it was opened with.
#[derive(Default)]
struct NotSearched {
    query: String,
    gaps: Vec<Gap>,
    counts: Counts,
}

/// What a table column holds. The Query column is only there for several searches.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Column {
    Rank,
    Query,
    Filename,
    Type,
    Score,
    Location,
    Modified,
    Path,
}

/// One window's data; the widgets hold everything else.
#[derive(Default)]
struct State {
    folders: Rc<VecModel<Folder>>,
    groups: Rc<VecModel<FileGroup>>,
    rows: Rc<VecModel<Row>>,
    /// What each table row shows, always in the same order as `rows`.
    results: RefCell<Vec<Ranked>>,
    several_queries: Cell<bool>,
    /// Matching files, which is more than `results` holds if the list was cut.
    matched: Cell<usize>,
    /// The status line of the finished search.
    summary: RefCell<String>,
    /// Follows `summary` while a cut list is sorted by something other than rank.
    sort_note: RefCell<String>,
    not_searched: RefCell<Rc<NotSearched>>,
    search: RefCell<Option<Search>>,
    timer: Timer,
    last_press: Cell<Option<(i32, Instant)>>,
}

fn main() {
    let log = logging::to_file(&index::data_dir().join("logs"));
    log::info!("Drive Search {} starting", env!("CARGO_PKG_VERSION"));
    let run = || -> Result<()> {
        // Folders may be given as arguments, for example in a shortcut. They are made
        // absolute because they are remembered.
        let folders: Vec<Folder> = std::env::args()
            .skip(1)
            .map(|path| std::path::absolute(&path).map_or(path, |full| full.display().to_string()))
            .map(|path| Folder { path: path.into(), selected: false })
            .collect();
        open_window((!folders.is_empty()).then_some(folders))?;
        slint::run_event_loop()?;
        Ok(())
    };
    let problem = match std::panic::catch_unwind(run) {
        Ok(Ok(())) => return,
        Ok(Err(error)) => error.to_string(),
        Err(_) => "An unexpected error occurred.".into(),
    };
    log::error!("{problem}");
    let details = log.map(|path| format!("\n\nDetails are in {}", path.display())).unwrap_or_default();
    MessageDialog::new().set_level(MessageLevel::Error).set_title(APP).set_description(format!("{problem}{details}")).show();
}

/// Open a window with the saved options. `folders` replaces the saved folders.
fn open_window(folders: Option<Vec<Folder>>) -> Result<()> {
    let window = MainWindow::new()?;
    let state = Rc::new(State::default());
    for (name, types) in filetypes::GROUPS {
        let types: VecModel<_> = types.iter().map(|t| FileType { name: (*t).into(), on: false }).collect();
        state.groups.push(FileGroup { name: name.into(), all: false, types: ModelRc::new(types) });
    }
    window.set_folders(state.folders.clone().into());
    window.set_file_groups(state.groups.clone().into());
    window.set_rows(state.rows.clone().into());
    window.set_columns(columns(false));
    let names = |names: Vec<String>| ModelRc::new(names.into_iter().map(SharedString::from).collect::<VecModel<_>>());
    window.set_strictness_names(names(Strictness::ALL.map(|s| format!("{s:?}")).into()));
    window.set_size_limit_names(names(SIZE_LIMITS_MB.map(|mb| format!("{mb} MB")).into()));
    let saved = settings::load(&settings::default_path());
    apply_settings(&window, &state, &saved);
    if let Some(folders) = folders {
        state.folders.set_vec(folders);
    }

    // Connects a callback to code that also gets the window and its state.
    macro_rules! on {
        ($callback:ident, |$w:ident, $s:ident $(, $arg:ident)*| $body:expr) => {{
            let (weak, state) = (window.as_weak(), state.clone());
            window.$callback(move |$($arg),*| {
                let ($w, $s) = (&weak.unwrap(), &state);
                $body
            });
        }};
    }
    on!(on_help, |w, _s| report(w, show_help()));
    on!(on_new_window, |w, s| report(w, open_window(Some(s.folders.iter().collect()))));
    on!(on_add_folders, |w, s| add_folders(w, s));
    on!(on_toggle_folder, |_w, s, i| {
        if let Some(mut folder) = s.folders.row_data(i as usize) {
            folder.selected = !folder.selected;
            s.folders.set_row_data(i as usize, folder);
        }
    });
    on!(on_remove_folders, |_w, s| s.folders.set_vec(s.folders.iter().filter(|f| !f.selected).collect::<Vec<_>>()));
    on!(on_clear_folders, |_w, s| s.folders.set_vec(Vec::new()));
    on!(on_set_type, |w, s, group, i, on| set_types(w, s, Some(group as usize), Some(i as usize), |_| on));
    on!(on_set_group, |w, s, group, on| set_types(w, s, Some(group as usize), None, |_| on));
    on!(on_clear_types, |w, s| set_types(w, s, None, None, |_| false));
    on!(on_show_index, |w, _s| show_index(w));
    on!(on_clear_index, |w, _s| clear_index(w));
    on!(on_search, |w, s| report(w, start(w, s)));
    on!(on_stop, |w, s| {
        if let Some(search) = &*s.search.borrow() {
            search.cancel.store(true, atomic::Ordering::Relaxed);
            w.set_stopping(true);
            w.set_status("Stopping…".into());
        }
    });
    on!(on_export, |w, s| export_results(w, s));
    on!(on_show_gaps, |w, s| report(w, show_gaps(s)));
    on!(on_open_row, |w, s, row| open_row(w, s, row));
    on!(on_show_in_folder, |w, s, row| {
        if let Some(path) = path_at(s, row) {
            show_path_in_folder(w, path);
        }
    });
    on!(on_copy_path, |w, s, row| {
        if let Some(path) = path_at(s, row) {
            w.invoke_copy_text(path.display().to_string().into());
        }
    });
    on!(on_row_selected, |w, s, row| {
        let text = s.results.borrow().get(row as usize).map(|r| preview(&r.m)).unwrap_or_default();
        w.set_preview(text.into());
    });
    on!(on_sort_by, |w, s, column, ascending| sort_by(w, s, column, ascending));
    on!(on_show_recent, |w, _s| show_recent(w));
    on!(on_clear_recent, |_w, _s| update_settings(|saved| saved.recent.clear()));
    on!(on_row_pressed, |w, s, row| {
        let previous = s.last_press.replace(Some((row, Instant::now())));
        if previous.is_some_and(|(last, at)| last == row && at.elapsed() < DOUBLE_CLICK) {
            s.last_press.take();
            open_row(w, s, row);
        }
    });
    window.window().on_close_requested(move || {
        if let Some(search) = &*state.search.borrow() {
            search.cancel.store(true, atomic::Ordering::Relaxed);
        }
        state.timer.stop();
        CloseRequestResponse::HideWindow
    });
    window.show()?; // the window stays alive for as long as it is shown
    Ok(())
}

fn show_help() -> Result<()> {
    let help = HelpWindow::new()?;
    help.set_version(env!("CARGO_PKG_VERSION").into());
    help.show()?;
    Ok(())
}

// Dialogs are asynchronous because Windows does not show one that is opened while
// an assistive tool, such as a screen reader, is pressing the button for it.

fn wait_for(work: impl Future<Output = ()> + 'static) {
    slint::spawn_local(work).expect("the event loop is not running");
}

fn message(window: &impl ComponentHandle, level: MessageLevel, text: &str) -> AsyncMessageDialog {
    AsyncMessageDialog::new().set_parent(&window.window().window_handle()).set_title(APP).set_level(level).set_description(text)
}

fn report(window: &impl ComponentHandle, result: Result<()>) {
    if let Err(error) = result {
        log::warn!("{error:#}");
        let dialog = message(window, MessageLevel::Warning, &format!("{error:#}"));
        wait_for(async move {
            dialog.show().await;
        });
    }
}

// --- Folders, file types, index ---------------------------------------------------

fn add_folders(window: &MainWindow, state: &Rc<State>) {
    let mut dialog = AsyncFileDialog::new().set_parent(&window.window().window_handle()).set_title("Add folders to search");
    if let Some(last) = state.folders.iter().last() {
        dialog = dialog.set_directory(last.path.as_str());
    }
    let state = state.clone();
    wait_for(async move {
        for folder in dialog.pick_folders().await.unwrap_or_default() {
            let path = SharedString::from(folder.path().display().to_string());
            if !state.folders.iter().any(|f| f.path == path) {
                state.folders.push(Folder { path, selected: false });
            }
        }
    });
}

/// Tick or clear one type, one group, or everything.
fn set_types(window: &MainWindow, state: &State, group: Option<usize>, only: Option<usize>, on: impl Fn(&str) -> bool) {
    for g in (0..state.groups.row_count()).filter(|g| group.is_none_or(|group| group == *g)) {
        let Some(mut entry) = state.groups.row_data(g) else { continue };
        for i in (0..entry.types.row_count()).filter(|i| only.is_none_or(|only| only == *i)) {
            let Some(mut kind) = entry.types.row_data(i) else { continue };
            kind.on = on(&kind.name);
            entry.types.set_row_data(i, kind);
        }
        entry.all = entry.types.iter().all(|t| t.on);
        state.groups.set_row_data(g, entry);
    }
    let selected = selected_types(state);
    window.set_file_types_label(match selected.len() {
        0 => "All".into(),
        1 => selected.into_iter().next().unwrap_or_default().into(),
        n => format!("{n} types").into(),
    });
}

fn selected_types(state: &State) -> HashSet<String> {
    let mut selected = HashSet::new();
    for group in state.groups.iter() {
        selected.extend(group.types.iter().filter(|t| t.on).map(|t| String::from(t.name)));
    }
    selected
}

fn show_index(window: &MainWindow) {
    window.set_index_text("Loading…".into());
    let weak = window.as_weak();
    std::thread::spawn(move || {
        let text = match index::stats(&index::default_path()) {
            Ok(stats) => format!("{} files, {:.1} MB used", grouped(stats.files), stats.bytes as f64 / 1_048_576.0),
            Err(error) => format!("Not available: {error}"),
        };
        let _ = weak.upgrade_in_event_loop(move |window| window.set_index_text(text.into()));
    });
}

fn clear_index(window: &MainWindow) {
    let question = "Delete the index? The saved text is removed from your Windows profile, and files are read again on the next search.";
    let dialog = message(window, MessageLevel::Info, question).set_buttons(MessageButtons::YesNo);
    let weak = window.as_weak();
    wait_for(async move {
        if let (MessageDialogResult::Yes, Some(window)) = (dialog.show().await, weak.upgrade()) {
            report(&window, index::clear(&index::default_path()));
        }
    });
}

// --- Remembered settings -----------------------------------------------------------

fn apply_settings(window: &MainWindow, state: &State, saved: &Settings) {
    let folders = saved.folders.iter().map(|path| Folder { path: path.into(), selected: false });
    state.folders.set_vec(folders.collect::<Vec<_>>());
    set_types(window, state, None, None, |name| saved.file_types.iter().any(|t| t == name));
    window.set_content(saved.content);
    window.set_use_index(saved.use_index);
    window.set_read_online(saved.read_online);
    window.set_case_sensitive(saved.case_sensitive);
    window.set_size_limit(size_choice(saved.max_content_mb));
    window.set_strictness(Strictness::ALL.iter().position(|s| *s == saved.strictness()).unwrap_or_default() as i32);
}

/// The position of a size in the list; the default's if it is no longer offered.
fn size_choice(mb: u64) -> i32 {
    let position = |wanted| SIZE_LIMITS_MB.iter().position(|mb| *mb == wanted);
    position(mb).or_else(|| position(engine::DEFAULT_MAX_CONTENT_MB)).unwrap_or_default() as i32
}

/// Change the saved settings. A failure is only logged.
fn update_settings(change: impl FnOnce(&mut Settings)) {
    let path = settings::default_path();
    let mut saved = settings::load(&path);
    change(&mut saved);
    if let Err(error) = settings::save(&path, &saved) {
        log::warn!("{error:#}");
    }
}

/// Save what this window is searching for. The recent list is read again first,
/// as other windows add to it.
fn remember(window: &MainWindow, state: &State) {
    let mut file_types: Vec<String> = selected_types(state).into_iter().collect();
    file_types.sort();
    update_settings(|saved| {
        *saved = Settings {
            folders: state.folders.iter().map(|f| f.path.into()).collect(),
            content: window.get_content(),
            max_content_mb: SIZE_LIMITS_MB[window.get_size_limit().clamp(0, 3) as usize],
            use_index: window.get_use_index(),
            read_online: window.get_read_online(),
            case_sensitive: window.get_case_sensitive(),
            strictness: format!("{:?}", Strictness::ALL[window.get_strictness().clamp(0, 3) as usize]),
            file_types,
            recent: std::mem::take(&mut saved.recent),
        };
        saved.add_recent(&window.get_query());
    });
}

fn show_recent(window: &MainWindow) {
    let recent = settings::load(&settings::default_path()).recent;
    let entries = recent.into_iter().map(|query| Recent { title: menu_title(&query).into(), query: query.into() });
    window.set_recent(ModelRc::new(entries.collect::<VecModel<_>>()));
}

/// Windows menus read a single `&` as "underline the next letter".
fn menu_title(query: &str) -> String {
    let mut title: String = query.chars().take(MENU_CHARS).collect();
    if title.len() < query.len() {
        title.push('…');
    }
    title.replace('&', "&&")
}

// --- Searching ------------------------------------------------------------------------

fn start(window: &MainWindow, state: &Rc<State>) -> Result<()> {
    if state.search.borrow().is_some() {
        return Ok(());
    }
    let roots: Vec<PathBuf> = state.folders.iter().map(|f| PathBuf::from(f.path.as_str())).collect();
    if roots.is_empty() {
        return Err(anyhow!("Please add at least one folder to search."));
    }
    let strictness = Strictness::ALL[window.get_strictness().clamp(0, 3) as usize];
    let queries = parse_queries(&window.get_query(), window.get_case_sensitive(), strictness)?;
    if queries.is_empty() {
        return Err(anyhow!("Please enter something to search for."));
    }
    let several = queries.len() > 1;
    let types = selected_types(state);
    let content = window.get_content();
    let use_index = content && window.get_use_index();
    let limit = SIZE_LIMITS_MB[window.get_size_limit().clamp(0, 3) as usize];
    let mut options = Options {
        roots,
        queries,
        scan: ScanOptions { extensions: (!types.is_empty()).then_some(types), ..Default::default() },
        content,
        max_content: limit * 1024 * 1024,
        read_online: window.get_read_online(),
        top: TOP,
        ..Default::default()
    };

    let cancel = Arc::new(AtomicBool::new(false));
    let (sender, messages) = channel();
    let stop = cancel.clone();
    std::thread::Builder::new().name("search".into()).spawn(move || {
        let mut index_problem = None;
        if use_index {
            match Index::open(&index::default_path(), index::DEFAULT_MAX_BYTES) {
                Ok(index) => options.index = Some(index),
                Err(error) => {
                    log::warn!("Searching without the index: {error}");
                    index_problem = Some(error.to_string());
                }
            }
        }
        // A closed window no longer listens; its search is already cancelled.
        let outcome = engine::run_search(options, stop, &mut |event| {
            let _ = sender.send(Message::Event(event));
        });
        let _ = sender.send(Message::Done(Box::new(outcome), index_problem));
    })?;

    remember(window, state);
    window.invoke_clear_selection();
    state.results.borrow_mut().clear();
    show_rows(state);
    state.several_queries.set(several);
    state.matched.set(0);
    state.sort_note.take();
    state.not_searched.take();
    window.set_has_gaps(false);
    state.search.replace(Some(Search { cancel, messages, started: Instant::now(), reading_since: None }));
    window.set_columns(columns(several));
    window.set_searching(true);
    window.set_stopping(false);
    window.set_has_results(false);
    window.set_progress(-1.0);
    window.set_current_file(SharedString::new());
    window.set_status("Scanning…".into());
    let (weak, weak_state) = (window.as_weak(), Rc::downgrade(state));
    state.timer.start(TimerMode::Repeated, POLL, move || {
        if let (Some(window), Some(state)) = (weak.upgrade(), weak_state.upgrade()) {
            poll(&window, &state);
        }
    });
    Ok(())
}

/// Show everything the search thread has reported since the last call.
fn poll(window: &MainWindow, state: &State) {
    let mut borrowed = state.search.borrow_mut();
    let Some(search) = borrowed.as_mut() else { return };
    let mut progress = None;
    let mut fresh = Vec::new();
    let done = loop {
        match search.messages.try_recv() {
            Ok(Message::Event(Event::Found(found))) => fresh.push(found),
            Ok(Message::Event(event)) => progress = Some(event),
            Ok(Message::Done(outcome, index_problem)) => break Some(Some((outcome, index_problem))),
            Err(TryRecvError::Empty) => break None,
            Err(TryRecvError::Disconnected) => break Some(None),
        }
    };
    let elapsed = search.started.elapsed();
    if let Some(outcome) = done {
        *borrowed = None;
        drop(borrowed);
        state.timer.stop();
        window.set_searching(false);
        if let Some((outcome, index_problem)) = outcome {
            finish(window, state, *outcome, index_problem.as_deref(), elapsed);
        } else {
            state.summary.replace("The search did not finish.".into());
            window.set_status("The search did not finish.".into());
            let log = index::data_dir().join("logs");
            report(window, Err(anyhow!("The search stopped unexpectedly. See the log in {}.", log.display())));
        }
        return;
    }

    let mut results = state.results.borrow_mut();
    for found in fresh.into_iter().take(TOP.saturating_sub(results.len())) {
        let ranked = Ranked { rank: results.len() + 1, m: found };
        state.rows.push(table_row(&ranked, state.several_queries.get()));
        results.push(ranked);
    }
    if window.get_stopping() {
        return;
    }
    let Some(Event::Progress { scanning, scanned, read, to_read, current }) = progress else { return };
    window.set_current_file(current.into());
    if scanning {
        let inside = if read > 0 { format!(", searched inside {}", grouped(read)) } else { String::new() };
        window.set_status(format!("Scanning… {} files{inside}  ·  {} elapsed", grouped(scanned), duration(elapsed)).into());
        return;
    }
    let (since, base) = *search.reading_since.get_or_insert((Instant::now(), read));
    window.set_progress(read as f32 / to_read.max(1) as f32);
    let left = time_left(read - base, to_read - read, since.elapsed());
    let left = left.map(|t| format!("  ·  about {} left", duration(t))).unwrap_or_default();
    let done = format!("Searched inside {} of {} files{left}  ·  {} elapsed", grouped(read), grouped(to_read), duration(elapsed));
    window.set_status(done.into());
}

fn finish(window: &MainWindow, state: &State, outcome: Outcome, index_problem: Option<&str>, elapsed: Duration) {
    let summary = summary(&outcome, index_problem, elapsed);
    log::info!("Search finished in {}: {} results, {:?}", duration(elapsed), outcome.matched, outcome.counts);
    let results = outcome.results.into_iter().enumerate().map(|(i, m)| Ranked { rank: i + 1, m });
    state.results.replace(results.collect());
    state.matched.set(outcome.matched);
    window.invoke_clear_selection();
    clear_sort_arrows(window.get_columns());
    show_rows(state);
    window.set_has_results(!state.results.borrow().is_empty());
    window.set_has_gaps(!outcome.gaps.is_empty());
    let not_searched = NotSearched { query: window.get_query().into(), gaps: outcome.gaps, counts: outcome.counts };
    state.not_searched.replace(Rc::new(not_searched));
    window.set_status(summary.as_str().into());
    state.summary.replace(summary);
}

/// Replace the table's rows with `results`.
fn show_rows(state: &State) {
    // A second click must not pair with one on the file that was in this row before.
    state.last_press.take();
    let several = state.several_queries.get();
    let rows = state.results.borrow().iter().map(|r| table_row(r, several)).collect::<Vec<_>>();
    state.rows.set_vec(rows);
}

fn summary(outcome: &Outcome, index_problem: Option<&str>, elapsed: Duration) -> String {
    let counts = &outcome.counts;
    let start = if outcome.cancelled { "Stopped. Scanned" } else { "Scanned" };
    let inside = if counts.read > 0 { format!(", searched inside {},", grouped(counts.read)) } else { String::new() };
    let mut text = format!("{start} {} files{inside} in {}.  ", grouped(counts.scanned), duration(elapsed));
    text += &match (outcome.results.len(), outcome.matched) {
        (0, _) => "No results.".to_owned(),
        (1, 1) => "1 result.".to_owned(),
        (shown, all) if shown < all => format!("Showing the best {} of {} results.", grouped(shown as u64), grouped(all as u64)),
        (shown, _) => format!("{} results.", grouped(shown as u64)),
    };
    let gaps = counts.gaps();
    if !gaps.is_empty() {
        text += &format!("  Not searched: {}.", gaps.join("; "));
    }
    if let Some(reason) = index_problem {
        text += &format!("  The index was not used: {}.", reason.trim_end_matches('.'));
    }
    text
}

// --- Not searched ------------------------------------------------------------------------

/// Open the list of what the last search could not look at.
fn show_gaps(state: &State) -> Result<()> {
    let list = state.not_searched.borrow().clone();
    let window = GapsWindow::new()?;
    let mut heading = format!("Not searched in the search for “{}”.", list.query);
    for note in engine::cut_notes(&list.counts, &list.gaps) {
        heading = heading + "\n" + &note;
    }
    window.set_heading(heading.into());
    let columns = vec![column("Reason", 250.0, 0.0), column("Path", 400.0, 2.0), column("Details", 200.0, 1.0)];
    window.set_columns(ModelRc::new(VecModel::from(columns)));
    let rows = list.gaps.iter().map(|g| table_cells([g.kind.label().into(), g.path.display().to_string(), g.reason.clone()]));
    window.set_rows(ModelRc::new(rows.collect::<VecModel<_>>()));

    let (weak, shown) = (window.as_weak(), list.clone());
    window.on_show_in_folder(move |row| {
        if let (Some(window), Some(gap)) = (weak.upgrade(), shown.gaps.get(row as usize)) {
            show_path_in_folder(&window, gap.path.clone());
        }
    });
    let weak = window.as_weak();
    window.on_copy_list(move || {
        if let Some(window) = weak.upgrade() {
            window.invoke_copy_text(gap_text(&list).into());
        }
    });
    let weak = window.as_weak();
    window.on_header_clicked(move || {
        if let Some(window) = weak.upgrade() {
            clear_sort_arrows(window.get_columns());
        }
    });
    window.show()?;
    Ok(())
}

/// The whole list as tab-separated text, ready to paste into a spreadsheet.
fn gap_text(list: &NotSearched) -> String {
    let mut text = "Reason\tPath\tDetails\r\n".to_owned();
    for gap in &list.gaps {
        // Details can quote a file, so keep a spreadsheet from reading them as a formula.
        let quote = if gap.reason.starts_with(['=', '+', '-', '@']) { "'" } else { "" };
        text += &format!("{}\t{}\t{quote}{}\r\n", gap.kind.label(), gap.path.display(), gap.reason);
    }
    for note in engine::cut_notes(&list.counts, &list.gaps) {
        text += &format!("{note}\r\n");
    }
    text
}

// --- Results -----------------------------------------------------------------------------

/// The table's columns from left to right.
fn column_kinds(several_queries: bool) -> impl Iterator<Item = Column> {
    use Column::*;
    let all = [Rank, Query, Filename, Type, Score, Location, Modified, Path];
    all.into_iter().filter(move |column| several_queries || *column != Query)
}

fn column(title: &str, width: f32, stretch: f32) -> TableColumn {
    let mut column = TableColumn::default();
    column.title = title.into();
    column.width = width;
    column.min_width = width.min(50.0);
    column.horizontal_stretch = stretch;
    column
}

fn columns(several_queries: bool) -> ModelRc<TableColumn> {
    let all = column_kinds(several_queries).map(|kind| match kind {
        Column::Rank => column("Rank", 75.0, 0.0),
        Column::Query => column("Query", 110.0, 0.0),
        Column::Filename => column("Filename", 220.0, 1.0),
        Column::Type => column("Type", 75.0, 0.0),
        Column::Score => column("Score", 75.0, 0.0),
        Column::Location => column("Location", 170.0, 0.0),
        Column::Modified => column("Modified", 125.0, 0.0),
        Column::Path => column("Path", 300.0, 2.0),
    });
    ModelRc::new(all.collect::<VecModel<_>>())
}

fn table_row(r: &Ranked, several_queries: bool) -> Row {
    let m = &r.m;
    let cells = column_kinds(several_queries).map(|kind| match kind {
        Column::Rank => r.rank.to_string(),
        Column::Query => m.query.clone(),
        Column::Filename => m.file_name(),
        Column::Type => m.kind.label().into(),
        Column::Score => format!("{:.0}", m.score),
        Column::Location => m.location.clone(),
        Column::Modified => m.modified_text(),
        Column::Path => m.path.display().to_string(),
    });
    table_cells(cells)
}

fn table_cells(cells: impl IntoIterator<Item = String>) -> Row {
    ModelRc::new(cells.into_iter().map(|c| StandardListViewItem::from(c.as_str())).collect::<VecModel<_>>())
}

/// Ascending order of one column, by value rather than by the text shown.
fn compare(column: Column, a: &Ranked, b: &Ranked) -> Ordering {
    let text = |a: &str, b: &str| a.to_lowercase().cmp(&b.to_lowercase());
    let (x, y) = (&a.m, &b.m);
    match column {
        Column::Rank => a.rank.cmp(&b.rank),
        Column::Query => text(&x.query, &y.query),
        Column::Filename => text(&x.file_name(), &y.file_name()),
        Column::Type => text(x.kind.label(), y.kind.label()),
        Column::Score => x.score.total_cmp(&y.score),
        Column::Location => text(&x.location, &y.location),
        Column::Modified => x.modified.cmp(&y.modified),
        Column::Path => text(&x.path.to_string_lossy(), &y.path.to_string_lossy()),
    }
}

/// Stable, so equal values keep the order they were in, whichever the direction.
fn sort_results(results: &mut [Ranked], column: Column, ascending: bool) {
    results.sort_by(|a, b| if ascending { compare(column, a, b) } else { compare(column, b, a) });
}

fn sort_by(window: &MainWindow, state: &State, index: i32, ascending: bool) {
    // Live results are still arriving and will be replaced, so they are left alone.
    if state.search.borrow().is_some() || state.results.borrow().is_empty() {
        clear_sort_arrows(window.get_columns());
        return;
    }
    let Some(column) = column_kinds(state.several_queries.get()).nth(index as usize) else { return };
    sort_results(&mut state.results.borrow_mut(), column, ascending);
    window.invoke_clear_selection();
    show_rows(state);
    let (shown, matched) = (state.results.borrow().len(), state.matched.get());
    let note = if shown < matched && !matches!(column, Column::Rank | Column::Score) {
        format!("  Only the best {} of {} results are being sorted.", grouped(shown as u64), grouped(matched as u64))
    } else {
        String::new()
    };
    state.sort_note.replace(note);
    window.set_status(status(state).into());
}

/// The finished search's status line, with the sorting note if there is one.
fn status(state: &State) -> String {
    state.summary.borrow().clone() + &state.sort_note.borrow()
}

fn clear_sort_arrows(columns: ModelRc<TableColumn>) {
    // Changed in place, which keeps the column widths the user has set.
    for i in 0..columns.row_count() {
        if let Some(mut column) = columns.row_data(i) {
            column.sort_order = SortOrder::Unsorted;
            columns.set_row_data(i, column);
        }
    }
}

/// The full path and the reasons the file matched.
fn preview(m: &Match) -> String {
    let mut lines = vec![m.path.display().to_string()];
    if m.evidence.is_empty() {
        lines.push(m.snippet.clone());
    } else {
        lines.extend(m.evidence.iter().cloned());
    }
    lines.join("\n")
}

fn path_at(state: &State, row: i32) -> Option<PathBuf> {
    state.results.borrow().get(row as usize).map(|r| r.m.path.clone())
}

fn open_row(window: &MainWindow, state: &State, row: i32) {
    if let Some(path) = path_at(state, row) {
        let weak = window.as_weak();
        // Checked on its own thread, as a dropped network drive can take a long time to answer.
        // The file is opened back on this one: ShellExecuteW may need its thread to keep running.
        std::thread::spawn(move || {
            let there = check_still_there(&path);
            let _ = weak.upgrade_in_event_loop(move |window| report(&window, there.and_then(|()| open_file(&path))));
        });
    }
}

/// Errors are reported in `window`, the one that asked.
fn show_path_in_folder<W: ComponentHandle + 'static>(window: &W, path: PathBuf) {
    let weak = window.as_weak();
    // On its own thread, as the shell can take a long time over a network folder.
    std::thread::spawn(move || {
        let shown = check_still_there(&path).and_then(|()| reveal(&path));
        let _ = weak.upgrade_in_event_loop(move |window| report(&window, shown));
    });
}

/// A clear message for a file that has gone since the search.
fn check_still_there(path: &Path) -> Result<()> {
    match path.try_exists() {
        Ok(true) => Ok(()),
        Ok(false) => Err(anyhow!(
            "{} is no longer there. It may have been moved, renamed or deleted since the search, or its drive is not connected.",
            path.display()
        )),
        Err(error) => Err(anyhow!("Cannot reach {}: {error}", path.display())),
    }
}

#[cfg(windows)]
fn open_file(path: &Path) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    let file: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let null = std::ptr::null();
    // SAFETY: `file` is NUL-terminated and outlives the call; the other pointers may be null.
    let code = unsafe { ShellExecuteW(std::ptr::null_mut(), null, file.as_ptr(), null, null, SW_SHOWNORMAL) };
    // Values up to 32 are errors.
    if code as usize > 32 { Ok(()) } else { Err(anyhow!("Windows could not open {}", path.display())) }
}

#[cfg(not(windows))]
fn open_file(path: &Path) -> Result<()> {
    std::process::Command::new("xdg-open").arg(path).spawn()?;
    Ok(())
}

/// Open the file's folder with the file selected. The shell call is used because an
/// `explorer /select,` command line breaks on commas in paths.
#[cfg(windows)]
fn reveal(path: &Path) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::System::Com::{COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoInitializeEx, CoUninitialize};
    use windows_sys::Win32::UI::Shell::{ILCreateFromPathW, ILFree, SHOpenFolderAndSelectItems};
    // The shell does not accept the forward slashes a folder typed into a shortcut may have.
    let slash = |c| if c == u16::from(b'/') { u16::from(b'\\') } else { c };
    let file: Vec<u16> = path.as_os_str().encode_wide().map(slash).chain([0]).collect();
    let failed = || anyhow!("Windows could not show {} in its folder", path.display());
    // SAFETY: the reserved pointer must be null; success is balanced by CoUninitialize below.
    let com = unsafe { CoInitializeEx(std::ptr::null(), (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32) };
    // SAFETY: `file` is NUL-terminated and outlives the call.
    let item = unsafe { ILCreateFromPathW(file.as_ptr()) };
    let shown = !item.is_null() && {
        // SAFETY: `item` is a valid ID list. With no child items, its folder is opened and it is selected.
        let code = unsafe { SHOpenFolderAndSelectItems(item, 0, std::ptr::null(), 0) };
        // SAFETY: `item` came from ILCreateFromPathW and is freed once, here.
        unsafe { ILFree(item) };
        code >= 0
    };
    if com >= 0 {
        // SAFETY: balances the successful CoInitializeEx on this thread.
        unsafe { CoUninitialize() };
    }
    if shown { Ok(()) } else { Err(failed()) }
}

#[cfg(not(windows))]
fn reveal(path: &Path) -> Result<()> {
    open_file(path.parent().unwrap_or(path))
}

fn export_results(window: &MainWindow, state: &Rc<State>) {
    let dialog = AsyncFileDialog::new()
        .set_parent(&window.window().window_handle())
        .set_title("Export results")
        .set_file_name("results.xlsx")
        .add_filter("Excel workbook", &["xlsx"])
        .add_filter("CSV file", &["csv"]);
    let (weak, state) = (window.as_weak(), state.clone());
    wait_for(async move {
        let (Some(file), Some(window)) = (dialog.save_file().await, weak.upgrade()) else { return };
        let mut path = file.path().to_owned();
        if path.extension().is_none() {
            path.set_extension("xlsx");
        }
        let results: Vec<Match> = state.results.borrow().iter().map(|r| r.m.clone()).collect();
        let not_searched = state.not_searched.borrow().clone();
        let written = export::export(&results, &not_searched.gaps, &not_searched.counts, &path);
        if written.is_ok() {
            let exported = format!("  Exported {} results to {}", grouped(results.len() as u64), path.display());
            window.set_status((status(&state) + &exported).into());
        }
        report(&window, written);
    });
}

// --- Text ----------------------------------------------------------------------------------

fn duration(time: Duration) -> String {
    let seconds = time.as_secs_f64().round() as u64;
    match (seconds / 3600, seconds / 60 % 60, seconds % 60) {
        (0, 0, s) => format!("{s}s"),
        (0, m, s) => format!("{m}m {s:02}s"),
        (h, m, _) => format!("{h}h {m:02}m"),
    }
}

/// Estimate from the pace so far; `None` until there is enough to go on.
fn time_left(done: u64, remaining: u64, elapsed: Duration) -> Option<Duration> {
    (done >= 3 && elapsed.as_millis() >= 500).then(|| elapsed.mul_f64(remaining as f64 / done as f64))
}

#[cfg(test)]
mod tests {
    use super::*;
    use drive_search::engine::GapKind;

    #[test]
    fn numbers_and_times() {
        assert_eq!([0, 999, 1000, 1_234_567].map(grouped), ["0", "999", "1,000", "1,234,567"]);
        assert_eq!([45, 125, 3720].map(|s| duration(Duration::from_secs(s))), ["45s", "2m 05s", "1h 02m"]);
        assert_eq!(time_left(2, 9, Duration::from_secs(5)), None);
        assert_eq!(time_left(10, 20, Duration::from_secs(5)), Some(Duration::from_secs(10)));
    }

    #[test]
    fn summary_mentions_truncation_and_gaps() {
        let counts = Counts { scanned: 1500, read: 3, failed: 2, ..Default::default() };
        let text = summary(&Outcome { counts, ..Default::default() }, None, Duration::from_secs(4));
        assert_eq!(text, "Scanned 1,500 files, searched inside 3, in 4s.  No results.  Not searched: 2 files could not be read.");
    }

    #[test]
    fn summary_says_why_the_index_was_not_used() {
        let problem = Some("the index is in use by another Drive Search");
        let text = summary(&Outcome::default(), problem, Duration::from_secs(4));
        assert_eq!(text, "Scanned 0 files in 4s.  No results.  The index was not used: the index is in use by another Drive Search.");
    }

    #[test]
    fn the_not_searched_list_says_when_it_is_cut() {
        let gap = |kind, path: &str, reason: &str| Gap { kind, path: path.into(), reason: reason.into() };
        let list = NotSearched {
            query: "q".into(),
            gaps: vec![gap(GapKind::Folder, r"C:\a", "Access is denied."), gap(GapKind::Unreadable, r"C:\b.pdf", "=1+1")],
            counts: Counts { folders_failed: 1, failed: 3214, ..Default::default() },
        };
        let note = "Files that could not be read: the first 1 of 3,214 are listed.";
        let expected = [
            "Reason\tPath\tDetails",
            "Folders that could not be opened\tC:\\a\tAccess is denied.",
            "Files that could not be read\tC:\\b.pdf\t'=1+1",
            note,
        ];
        assert_eq!(gap_text(&list).lines().collect::<Vec<_>>(), expected);
    }

    #[test]
    fn the_default_size_is_one_of_the_choices() {
        assert_eq!(SIZE_LIMITS_MB[size_choice(engine::DEFAULT_MAX_CONTENT_MB) as usize], engine::DEFAULT_MAX_CONTENT_MB);
        assert_eq!(size_choice(7), size_choice(engine::DEFAULT_MAX_CONTENT_MB));
    }

    fn ranked(rank: usize, name: &str, score: f64, day: u64) -> Ranked {
        let m = Match {
            path: PathBuf::from(name),
            kind: drive_search::matching::Kind::Name,
            score,
            snippet: "snippet".into(),
            location: String::new(),
            modified: (std::time::UNIX_EPOCH + Duration::from_secs(day * 86_400)).into(),
            size: 1,
            query: "q".into(),
            evidence: Vec::new(),
        };
        Ranked { rank, m }
    }

    #[test]
    fn sorting_uses_values_and_keeps_equal_rows_in_order() {
        let mut results = vec![ranked(1, "a", 100.0, 5), ranked(2, "B", 9.0, 40), ranked(3, "c", 100.0, 40), ranked(4, "d", 9.0, 1)];
        let mut order = |column, ascending| {
            sort_results(&mut results, column, ascending);
            results.iter().map(|r| r.rank).collect::<Vec<_>>()
        };
        assert_eq!(order(Column::Score, true), [2, 4, 1, 3], "9 before 100, unlike the text");
        assert_eq!(order(Column::Rank, true), [1, 2, 3, 4]);
        assert_eq!(order(Column::Score, false), [1, 3, 2, 4]);
        assert_eq!(order(Column::Rank, true), [1, 2, 3, 4]);
        assert_eq!(order(Column::Modified, false), [2, 3, 1, 4]);
        assert_eq!(order(Column::Modified, true), [4, 1, 2, 3]);
        assert_eq!(order(Column::Filename, true), [1, 2, 3, 4], "case is ignored");
    }

    #[test]
    fn replacing_the_rows_forgets_the_last_press() {
        let state = State::default();
        state.last_press.set(Some((0, Instant::now())));
        show_rows(&state);
        assert_eq!(state.last_press.get(), None);
    }

    #[test]
    fn the_query_column_moves_the_others_along() {
        let result = ranked(7, "a", 1.0, 1);
        for (several, modified) in [(false, 5), (true, 6)] {
            assert_eq!(column_kinds(several).nth(modified), Some(Column::Modified));
            assert_eq!(columns(several).row_data(modified).unwrap().title, "Modified");
            assert_eq!(table_row(&result, several).row_data(modified).unwrap().text, result.m.modified_text().as_str());
        }
    }
}
