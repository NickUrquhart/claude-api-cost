//! What Task Scheduler runs every minute on Windows: it starts Python with no window, and still works
//! when Python is gone.
//!
//!   claude-api-cost-job.exe <pythonw.exe> <grace> <pending>
//!
//! While Scoop's Python is there it runs launcher.py, which is beside this program in the data folder,
//! and passes on its exit code. If Python has been missing for `grace` seconds (`scoop uninstall python`,
//! Scoop's folder deleted) it runs cleanup.ps1, which removes everything claude-api-cost set up, this
//! program included. While Scoop's folder for Python still holds a version (`scoop update python` is
//! running, or was interrupted) Python was not removed: the wait is `pending` seconds instead.
//!
//! It is a program of its own, not part of the tray, because the clean-up stops the tray by name. It
//! uses only Rust's standard library, reads no usage data and has no network code.

#![cfg_attr(windows, windows_subsystem = "windows")]

mod rules;

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use rules::Step;

/// launcher.py's way of saying "the program is gone: clean up". It can't do that while this waits for
/// it, because Windows doesn't delete a program that is running.
const CLEAN_UP_DUE: i32 = 75;

fn quiet(program: &Path) -> Command {
    let mut c = Command::new(program);
    c.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut c, 0x0800_0000); // CREATE_NO_WINDOW
    c
}

fn run(pythonw: &Path, dir: &Path, grace: u64, pending: u64) -> i32 {
    match rules::next(pythonw, dir, grace, pending) {
        Step::Wait => 0,
        Step::Run => {
            let launcher = dir.join("launcher.py");
            let code = quiet(pythonw).arg("-I").arg(&launcher).arg("--from-job").status().ok().and_then(|s| s.code());
            if code != Some(CLEAN_UP_DUE) {
                return code.unwrap_or(1);
            }
            i32::from(quiet(pythonw).arg("-I").arg(&launcher).arg("--clean-up").spawn().is_err())
        }
        Step::CleanUp => {
            let windows = std::env::var_os("SystemRoot").map_or_else(|| PathBuf::from(r"C:\Windows"), PathBuf::from);
            let powershell = windows.join(r"System32\WindowsPowerShell\v1.0\powershell.exe");
            let started = quiet(&powershell)
                .args(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"])
                .arg(dir.join("cleanup.ps1"))
                .spawn();
            i32::from(started.is_err())
        }
    }
}

fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--version" {
        return; // `start` asks this, to see that the program is allowed to run on this PC
    }
    let seconds = |i: usize| args.get(i).and_then(|a| a.to_str()).and_then(|s| s.parse::<u64>().ok());
    let exe = std::env::current_exe().ok();
    let code = match (args.first(), seconds(1), seconds(2), exe.as_deref().and_then(Path::parent)) {
        (Some(pythonw), Some(grace), Some(pending), Some(dir)) if args.len() == 3 => {
            run(Path::new(pythonw), dir, grace, pending)
        }
        _ => 2,
    };
    std::process::exit(code);
}
