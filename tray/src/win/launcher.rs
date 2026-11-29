//! The helper outside the sandbox. It sets the sandbox up, starts the tray inside it, restarts
//! it if it crashes, and opens the report (a fixed file in the data folder) when the tray asks.
//! It reads nothing from the tray but single 'R' bytes, and has no other function.

use std::io::Write;
use std::path::Path;
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, TRUE};
use windows_sys::Win32::Storage::FileSystem::ReadFile;
use windows_sys::Win32::System::Threading::{CreateMutexW, GetExitCodeProcess, WaitForSingleObject, INFINITE};
use windows_sys::Win32::UI::Shell::ShellExecuteW;
use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

use super::util::{locations, wide, REPORT};
use super::{sandbox, selftest, tray};

const MAX_RESTARTS: usize = 5;
const RESTART_WINDOW: Duration = Duration::from_secs(600);

fn open_report(dir: &Path) {
    let report = dir.join(REPORT);
    if !report.is_file() {
        return;
    }
    let (verb, file) = (wide("open"), wide(&report));
    // SAFETY: valid strings; opens the report in the default browser.
    unsafe { ShellExecuteW(null_mut(), verb.as_ptr(), file.as_ptr(), null(), null(), SW_SHOWNORMAL) };
}

/// Read the tray's pipe until it closes. Returns everything read in self-test mode.
fn serve(pipe: HANDLE, dir: &Path, selftest: bool) -> Vec<u8> {
    let mut collected = Vec::new();
    let mut buf = [0u8; 512];
    loop {
        let mut n = 0u32;
        // SAFETY: reading into a local buffer from our own pipe handle.
        let ok = unsafe { ReadFile(pipe, buf.as_mut_ptr(), buf.len() as u32, &mut n, null_mut()) };
        if ok == 0 || n == 0 {
            break;
        }
        let got = &buf[..n as usize];
        if selftest {
            if collected.len() < 64 * 1024 {
                collected.extend_from_slice(got);
            }
        } else if got.contains(&b'R') {
            open_report(dir);
        }
    }
    collected
}

fn wait_exit(process: HANDLE) -> u32 {
    let mut code = 1u32;
    // SAFETY: our own child's process handle, closed here.
    unsafe {
        WaitForSingleObject(process, INFINITE);
        GetExitCodeProcess(process, &mut code);
        CloseHandle(process);
    }
    code
}

pub fn run(selftest: bool) -> i32 {
    let mut out = std::io::stdout();
    let Some((exe, dir)) = locations() else {
        let _ = writeln!(out, "FAIL location: run this from claude-api-cost's data folder (`claude-api-cost start` puts it there)");
        return 2;
    };
    if !selftest {
        // One tray per sign-in. The mutex lives until this process exits.
        let name = wide("Local\\claude-api-cost-tray-launcher");
        // SAFETY: creating a named mutex.
        unsafe {
            CreateMutexW(null(), TRUE, name.as_ptr());
            if GetLastError() == ERROR_ALREADY_EXISTS {
                return 0;
            }
        }
    }
    let prepared = sandbox::profile().and_then(|sid| sandbox::grant_read(&dir, &sid).map(|()| sid));
    let sid = match prepared {
        Ok(sid) => sid,
        Err(e) => {
            let _ = writeln!(out, "FAIL sandbox setup: {e}");
            return 1;
        }
    };

    if selftest {
        let probe = dir.join(selftest::PROBE);
        let _ = std::fs::write(&probe, b"probe");
        let _ = writeln!(out, "{}", selftest::line("outside the sandbox, the icon can be shown", tray::probe()));
        let result = match sandbox::spawn(&exe, &dir, &sid, true) {
            Ok(child) => {
                let report = serve(child.pipe, &dir, true);
                // SAFETY: closing our read end.
                unsafe { CloseHandle(child.pipe) };
                let code = wait_exit(child.process);
                let _ = out.write_all(&report);
                if code == 0 { 0 } else { 1 }
            }
            Err(e) => {
                let _ = writeln!(out, "FAIL start in sandbox: {e}");
                1
            }
        };
        let _ = std::fs::remove_file(&probe);
        let _ = writeln!(out, "{}", if result == 0 { "All checks passed." } else { "Some checks failed." });
        return result;
    }

    let mut crashes: Vec<Instant> = Vec::new();
    loop {
        let child = match sandbox::spawn(&exe, &dir, &sid, false) {
            Ok(c) => c,
            Err(_) => return 1,
        };
        serve(child.pipe, &dir, false);
        // SAFETY: closing our read end.
        unsafe { CloseHandle(child.pipe) };
        if wait_exit(child.process) == 0 {
            return 0; // Quit from the menu, or another tray is already running
        }
        crashes.retain(|t| t.elapsed() < RESTART_WINDOW);
        crashes.push(Instant::now());
        if crashes.len() > MAX_RESTARTS {
            return 1;
        }
        std::thread::sleep(Duration::from_secs(5));
    }
}
