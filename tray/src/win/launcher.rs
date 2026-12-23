//! The helper, outside the sandbox. It sets the sandbox up, starts the reader inside it (and
//! restarts it if it stops), shows what the reader sends (the icon, its menu and the report window).

use std::io::Write;
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, TRUE};
use windows_sys::Win32::Storage::FileSystem::ReadFile;
use windows_sys::Win32::System::Threading::{CreateMutexW, TerminateProcess, WaitForSingleObject, INFINITE};

use super::util::{locations, wide};
use super::{sandbox, selftest, tray, window};
use crate::frame::{self, Display, Update};

/// After this many failures in a row the icon says so, rather than showing old figures.
const QUIET_FAILURES: u32 = 6;
/// A reader that ran this long was working: the next failure counts as the first.
const STEADY: Duration = Duration::from_secs(600);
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
    frame::relay(|buf| read_exact(pipe, buf), |u| match u {
        Update::Display(d) => tray::post(hwnd, d),
        Update::Report(r) => tray::post_report(hwnd, r),
    });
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

/// Set the sandbox up and keep the reader running in it, for as long as this program runs. A failure
/// is tried again, less and less often, so one that passes (a busy sign-in, a virus scan) mends itself.
fn supervise(exe: PathBuf, dir: PathBuf, hwnd: isize) {
    let mut sid = None;
    let mut failures = 0u32;
    loop {
        let began = Instant::now();
        if sid.is_none() {
            match sandbox::profile().and_then(|s| sandbox::prepare(&exe, &dir, &s).map(|()| s)) {
                Ok(s) => sid = Some(s),
                Err(e) => tray::post(hwnd, Display::waiting(&format!("Can't start: {e}"))),
            }
        }
        if let Some(s) = &sid {
            match sandbox::spawn(&exe, &dir, s, false) {
                Ok(child) => {
                    relay(child.pipe, hwnd);
                    close(&child);
                }
                Err(e) => {
                    tray::post(hwnd, Display::waiting(&format!("Can't start: {e}")));
                    sid = None; // set the sandbox up again next time
                }
            }
        }
        failures = if began.elapsed() >= STEADY { 1 } else { failures.saturating_add(1) };
        if failures == QUIET_FAILURES {
            tray::post(hwnd, Display::waiting("Not updating; trying again"));
        }
        std::thread::sleep(retry_delay(failures));
    }
}

/// 5 s after the first failure in a row, doubling to at most 10 minutes.
fn retry_delay(failures: u32) -> Duration {
    Duration::from_secs((5u64 << failures.saturating_sub(1).min(7)).min(600))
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

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Start {
    /// At sign-in, and by `claude-api-cost start`.
    Quiet,
    /// `claude-api-cost open`: a running tray shows the report; otherwise this one starts and does.
    Report,
    /// By an older build handing over to this one, which had the report open.
    TakeOver,
    Selftest,
}

pub fn run(start: Start) -> i32 {
    let Some((exe, dir)) = locations() else {
        let _ = writeln!(std::io::stdout(),
                         "FAIL location: run this from claude-api-cost's data folder (`claude-api-cost start` puts it there)");
        return 2;
    };
    if start == Start::Selftest {
        return run_selftest(&exe, &dir);
    }
    if start == Start::Report {
        if let Some(shown) = tray::ask_running_tray_for_report() {
            return i32::from(!shown);
        }
    }
    // One tray per sign-in; the mutex lasts as long as this process.
    match take_single_instance() {
        Some(m) => tray::hold_single_instance(m),
        // Another tray was only just starting: ask that one.
        None => return i32::from(start == Start::Report && tray::ask_running_tray_for_report() != Some(true)),
    }
    let Some(hwnd) = tray::create(&exe, &dir) else { return 1 };
    std::thread::spawn(move || supervise_always(exe, dir, hwnd));
    if start != Start::Quiet {
        window::show();
    }
    tray::run_loop()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retries_back_off_and_never_stop() {
        let secs: Vec<u64> = (1..=9).map(|n| retry_delay(n).as_secs()).collect();
        assert_eq!(secs, [5, 10, 20, 40, 80, 160, 320, 600, 600]);
        assert_eq!(retry_delay(u32::MAX).as_secs(), 600);
    }
}
