//! Inside the sandbox: turn the data files into display text and send it to the helper.

use std::path::Path;
use std::ptr::null_mut;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::HANDLE;
use windows_sys::Win32::Storage::FileSystem::WriteFile;

use super::sandbox::status_dir;
use super::util::{local, now, read_json};
use crate::{frame, model};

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

pub fn run(pipe: HANDLE, dir: &Path) -> i32 {
    let status = status_dir(dir);
    let mut last: Vec<u8> = Vec::new();
    let mut sent = Instant::now();
    loop {
        let t = now();
        let s = model::state(read_json(&status.join("limits.json")).as_ref(), read_json(&status.join("summary.json")).as_ref(), t);
        let frame = frame::encode(&model::icon(&s), &model::tooltip(&s, local(t), &local), &model::menu(&s, local(t), &local));
        if frame != last || sent.elapsed() >= AT_LEAST {
            let mut msg = (frame.len() as u32).to_le_bytes().to_vec();
            msg.extend_from_slice(&frame);
            if !write_all(pipe, &msg) {
                return 0; // the helper has gone
            }
            last = frame;
            sent = Instant::now();
        }
        std::thread::sleep(EVERY);
    }
}
