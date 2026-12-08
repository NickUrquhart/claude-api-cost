//! The helper, outside the sandbox. It sets the sandbox up, starts the reader inside it (and
//! restarts it if it stops), shows what the reader sends, and opens the report when asked.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, TRUE};
use windows_sys::Win32::Storage::FileSystem::ReadFile;
use windows_sys::Win32::System::Threading::{CreateMutexW, TerminateProcess, WaitForSingleObject, INFINITE};

use super::util::{locations, wide};
use super::{sandbox, selftest, tray};
use crate::frame::{self, Display};

const MAX_RESTARTS: usize = 5;
const RESTART_WINDOW: Duration = Duration::from_secs(600);
/// How long a new tray waits for an old one to let go of the mutex: 25 x 200 ms.
const HAND_OVER_TRIES: u32 = 25;
const HAND_OVER_WAIT: Duration = Duration::from_millis(200);

fn read_exact(pipe: HANDLE, mut buf: &mut [u8]) -> bool {
    while !buf.is_empty() {
        let mut n = 0u32;
        // SAFETY: reading into a local buffer from our own pipe handle.
        let ok = unsafe { ReadFile(pipe, buf.as_mut_ptr(), buf.len() as u32, &mut n, null_mut()) };
        if ok == 0 || n == 0 {
            return false;
        }
        buf = &mut buf[n as usize..];
    }
    true
}

/// Show each update from the reader. Returns when it stops or breaks the framing; an update
/// with invalid content is skipped and the previous display stays (see frame::relay).
fn relay(pipe: HANDLE, hwnd: isize) {
    frame::relay(|buf| read_exact(pipe, buf), |d| tray::post(hwnd, d));
}

fn close(child: &sandbox::Child) {
    // SAFETY: our own child's handles; the job's closing ends the reader if it is still running.
    unsafe {
        TerminateProcess(child.process, 1);
        WaitForSingleObject(child.process, 5000);
        CloseHandle(child.process);
        CloseHandle(child.pipe);
        CloseHandle(child.job);
    }
}

fn supervise(exe: PathBuf, dir: PathBuf, hwnd: isize) {
    let sid = match sandbox::profile() {
        Ok(s) => s,
        Err(e) => return tray::post(hwnd, Display::waiting(&format!("Can't start: {e}"))),
    };
    let mut stops: Vec<Instant> = Vec::new();
    loop {
        match sandbox::spawn(&exe, &dir, &sid, false) {
            Ok(child) => {
                relay(child.pipe, hwnd);
                close(&child);
            }
            Err(e) => tray::post(hwnd, Display::waiting(&format!("Can't start: {e}"))),
        }
        stops.retain(|t| t.elapsed() < RESTART_WINDOW);
        stops.push(Instant::now());
        if stops.len() > MAX_RESTARTS {
            return tray::post(hwnd, Display::waiting("Stopped updating. Run: claude-api-cost start"));
        }
        std::thread::sleep(Duration::from_secs(5));
    }
}

/// `supervise`, started again if it ever panics (the helper unwinds rather than aborts, see
/// win::main), so a bug there can't leave the icon frozen with nothing updating it.
fn supervise_always(exe: PathBuf, dir: PathBuf, hwnd: isize) {
    loop {
        let (e, d) = (exe.clone(), dir.clone());
        if std::panic::catch_unwind(move || supervise(e, d, hwnd)).is_ok() {
            return;
        }
        tray::post(hwnd, Display::waiting("Restarting the updater"));
        std::thread::sleep(Duration::from_secs(5));
    }
}

fn run_selftest(exe: &Path, dir: &Path) -> i32 {
    let mut out = std::io::stdout();
    let mut ok = true;
    let mut say = |text: String| {
        ok &= text.starts_with("PASS");
        let _ = writeln!(out, "{text}");
    };
    say(selftest::line("the helper can show the icon (outside the sandbox)", tray::probe()));
    let sid = match sandbox::profile().and_then(|sid| sandbox::prepare(exe, dir, &sid).map(|()| sid)) {
        Ok(s) => s,
        Err(e) => {
            say(format!("FAIL sandbox setup: {e}"));
            return 1;
        }
    };
    // The same file in the status folder (which the reader may read) and in the data folder itself
    // (which it may not): the reader checks both.
    let probes = [sandbox::status_dir(dir).join(selftest::PROBE), dir.join(selftest::PROBE)];
    for probe in &probes {
        let _ = std::fs::write(probe, b"probe");
    }
    match sandbox::spawn(exe, dir, &sid, true) {
        Ok(child) => {
            let mut report = Vec::new();
            let mut buf = [0u8; 512];
            loop {
                let mut n = 0u32;
                // SAFETY: reading into a local buffer from our own pipe.
                let r = unsafe { ReadFile(child.pipe, buf.as_mut_ptr(), buf.len() as u32, &mut n, null_mut()) };
                if r == 0 || n == 0 || report.len() > 64 * 1024 {
                    break;
                }
                report.extend_from_slice(&buf[..n as usize]);
            }
            // SAFETY: waiting for our own child before closing it.
            unsafe { WaitForSingleObject(child.process, INFINITE) };
            close(&child);
            for l in String::from_utf8_lossy(&report).lines() {
                say(l.to_string());
            }
        }
        Err(e) => say(format!("FAIL start the reader in its sandbox: {e}")),
    }
    for probe in &probes {
        let _ = std::fs::remove_file(probe);
    }
    let _ = writeln!(std::io::stdout(), "{}", if ok { "All checks passed." } else { "Some checks failed." });
    if ok { 0 } else { 1 }
}

/// Take the one-tray-per-sign-in mutex. An older tray handing over to this build keeps the mutex
/// until it has started us and then lets go as it exits, so a taken mutex is retried for a few
/// seconds before concluding that another tray is really running. None if one is.
fn take_single_instance() -> Option<HANDLE> {
    let name = wide("Local\\claude-api-cost-tray");
    for attempt in 0..HAND_OVER_TRIES {
        if attempt > 0 {
            std::thread::sleep(HAND_OVER_WAIT);
        }
        // SAFETY: creating (or opening) a named mutex; the handle is closed unless we keep it.
        unsafe {
            let m = CreateMutexW(null(), TRUE, name.as_ptr());
            if GetLastError() != ERROR_ALREADY_EXISTS {
                return Some(m);
            }
            if !m.is_null() {
                CloseHandle(m);
            }
        }
    }
    None
}

pub fn run(selftest: bool) -> i32 {
    let Some((exe, dir)) = locations() else {
        let _ = writeln!(std::io::stdout(),
                         "FAIL location: run this from claude-api-cost's data folder (`claude-api-cost start` puts it there)");
        return 2;
    };
    if selftest {
        return run_selftest(&exe, &dir);
    }
    // One tray per sign-in; the mutex lasts as long as this process.
    match take_single_instance() {
        Some(m) => tray::hold_single_instance(m),
        None => return 0,
    }
    let ready = sandbox::profile().and_then(|sid| sandbox::prepare(&exe, &dir, &sid));
    let Some(hwnd) = tray::create(&exe, &dir) else { return 1 };
    match ready {
        Ok(()) => {
            let (e, d) = (exe.clone(), dir.clone());
            std::thread::spawn(move || supervise_always(e, d, hwnd));
        }
        Err(e) => tray::post(hwnd, Display::waiting(&format!("Can't start: {e}"))),
    }
    tray::run_loop()
}
