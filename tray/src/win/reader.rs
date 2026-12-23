//! Inside the sandbox: turn the data files into display text and send it to the helper.

use std::path::Path;
use std::ptr::null_mut;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::HANDLE;
use windows_sys::Win32::Storage::FileSystem::WriteFile;

use super::sandbox::status_dir;
use super::util::{local, now, read_json, read_json_up_to};
use crate::{frame, model, report};

const EVERY: Duration = Duration::from_secs(5);
const AT_LEAST: Duration = Duration::from_secs(60);

pub fn write_all(pipe: HANDLE, mut bytes: &[u8]) -> bool {
    while !bytes.is_empty() {
        let mut n = 0u32;
        // SAFETY: writing a local buffer to our inherited pipe.
        let ok = unsafe { WriteFile(pipe, bytes.as_ptr(), bytes.len() as u32, &mut n, null_mut()) };
        if ok == 0 || n == 0 {
            return false;
        }
        bytes = &bytes[n as usize..];
    }
    true
}

/// Send one frame: its length, then its content. False if the helper has gone.
fn send(pipe: HANDLE, frame: &[u8]) -> bool {
    let mut msg = (frame.len() as u32).to_le_bytes().to_vec();
    msg.extend_from_slice(frame);
    write_all(pipe, &msg)
}

pub fn run(pipe: HANDLE, dir: &Path) -> i32 {
    let status = status_dir(dir);
    let mut last: Vec<u8> = Vec::new();
    let mut sent = Instant::now();
    let report_file = status.join("report.json");
    let mut report_seen = None;
    loop {
        // The report, only when its file has changed.
        let stamp = std::fs::metadata(&report_file).ok().map(|m| (m.modified().ok(), m.len()));
        if stamp.is_some() && stamp != report_seen {
            let json = read_json_up_to(&report_file, report::MAX_REPORT as u64);
            if json.is_some() {
                report_seen = stamp; // otherwise (a virus scanner has it open, say) try again next time
            }
            if let Some(r) = json.as_ref().and_then(report::from_json) {
                let bytes = report::encode(&r);
                if bytes.len() <= report::MAX_REPORT && !send(pipe, &bytes) {
                    return 0;
                }
            }
        }
        let t = now();
        let s = model::state(read_json(&status.join("limits.json")).as_ref(), read_json(&status.join("summary.json")).as_ref(), t);
        let frame = frame::encode(&model::icon(&s), &model::tooltip(&s, local(t), &local), &model::menu(&s, local(t), &local));
        if frame != last || sent.elapsed() >= AT_LEAST {
            if !send(pipe, &frame) {
                return 0; // the helper has gone
            }
            last = frame;
            sent = Instant::now();
        }
        std::thread::sleep(EVERY);
    }
}
