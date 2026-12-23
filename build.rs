use std::{env, fs, path::Path};

fn main() {
    slint_build::compile("ui/main.slint").expect("cannot compile the user interface");
    println!("cargo::rerun-if-changed=build.rs");

    // The rustup-only toolchain (see .cargo/config.toml) has no import libraries
    // for these system DLLs, but its linker can use the DLLs themselves. They are
    // copied so that the linker does not pick up the rest of System32 as well.
    if env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("gnu") && env::var("CARGO_CFG_TARGET_ABI").as_deref() == Ok("llvm") {
        let system = Path::new(&env::var("SystemRoot").expect("SystemRoot is not set")).join("System32");
        let out = env::var("OUT_DIR").unwrap();
        for dll in ["advapi32.dll", "gdi32.dll", "opengl32.dll", "shell32.dll"] {
            fs::copy(system.join(dll), Path::new(&out).join(dll)).expect("cannot copy a system DLL");
        }
        println!("cargo::rustc-link-search=native={out}");
    }
}
