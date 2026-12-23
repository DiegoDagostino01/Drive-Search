# Drive Search

A Windows app, written in Rust, that searches local folders, mapped drives and
network shares by file name and, optionally, file content. One library with two
front ends: a command line (`drive-search`) and a Slint desktop app
(`drive-search-gui`). `ARCHITECTURE.md` is the source of truth; read it first.

## Rules that matter most

- **Never miss silently.** Anything not searched is counted and shown.
- **Files are untrusted.** Contain parser panics, and limit memory and recursion.
- Only `src/bin/drive-search-gui.rs` and `ui/` know about Slint. Search logic
  stays in the library, so the command line gets it too.
- Never write to searched folders.
- Raise `extract::VERSION` when extraction gives different text for the same file.
- New logic gets a test that fails without it.
- When users will notice a change, update `README.md`, the Help window and
  `VERSION_HISTORY.md`.

## Build and test

```powershell
rustup default stable-x86_64-pc-windows-gnullvm
cargo build --release
cargo test
```

Only Rust from rustup is needed: no Visual Studio, C compiler or administrator
rights. rustfmt is not used, so do not run `cargo fmt`.
