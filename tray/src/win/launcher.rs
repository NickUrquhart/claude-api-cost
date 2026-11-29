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

/// Show each update from the reader. Returns when it stops or sends anything malformed.
fn relay(pipe: HANDLE, hwnd: isize) {
    loop {
        let mut len = [0u8; 4];
        if !read_exact(pipe, &mut len) {
            return;
        }
        let n = u32::from_le_bytes(len) as usize;
        if n > frame::MAX_FRAME {
            return;
        }
        let mut buf = vec![0u8; n];
        if !read_exact(pipe, &mut buf) {
            return;
        }
        match frame::decode(&buf) {
            Some(d) => tray::post(hwnd, d),
            None => return,
        }
    }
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

fn run_selftest(exe: &Path, dir: &Path) -> i32 {
    let mut out = std::io::stdout();
    let mut ok = true;
    let mut say = |text: String| {
        ok &= text.starts_with("PASS");
        let _ = writeln!(out, "{text}");
    };
    say(selftest::line("the helper can show the icon (outside the sandbox)", tray::probe()));
    let sid = match sandbox::profile().and_then(|sid| sandbox::grant_read(dir, &sid).map(|()| sid)) {
        Ok(s) => s,
        Err(e) => {
            say(format!("FAIL sandbox setup: {e}"));
            return 1;
        }
    };
    let probe = dir.join(selftest::PROBE);
    let _ = std::fs::write(&probe, b"probe");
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
    let _ = std::fs::remove_file(&probe);
    let _ = writeln!(std::io::stdout(), "{}", if ok { "All checks passed." } else { "Some checks failed." });
    if ok { 0 } else { 1 }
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
    let name = wide("Local\\claude-api-cost-tray");
    // SAFETY: creating a named mutex.
    unsafe {
        let m = CreateMutexW(null(), TRUE, name.as_ptr());
        if GetLastError() == ERROR_ALREADY_EXISTS {
            return 0;
        }
        tray::hold_single_instance(m);
    }
    let ready = sandbox::profile().and_then(|sid| sandbox::grant_read(&dir, &sid));
    let Some(hwnd) = tray::create(&exe, &dir) else { return 1 };
    match ready {
        Ok(()) => {
            let (e, d) = (exe.clone(), dir.clone());
            std::thread::spawn(move || supervise(e, d, hwnd));
        }
        Err(e) => tray::post(hwnd, Display::waiting(&format!("Can't start: {e}"))),
    }
    tray::run_loop()
}
