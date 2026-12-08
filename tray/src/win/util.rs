use std::ffi::OsStr;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use windows_sys::Win32::Foundation::{FILETIME, SYSTEMTIME};
use windows_sys::Win32::System::Time::{FileTimeToSystemTime, SystemTimeToTzSpecificLocalTime};

use crate::json::{self, Value};
use crate::model::{self, Local};

pub const DATA_DIR_NAME: &str = "claude-api-cost";
/// The subfolder of the data folder that holds only limits.json and summary.json: all the sandbox may read.
pub const STATUS_DIR_NAME: &str = "status";
pub const REPORT: &str = "report.html";

pub fn wide(s: impl AsRef<OsStr>) -> Vec<u16> {
    s.as_ref().encode_wide().chain(Some(0)).collect()
}

/// Copy text into a fixed UTF-16 buffer (always terminated).
pub fn copy_wide(dst: &mut [u16], s: &str) {
    let mut n = 0;
    for (i, c) in s.encode_utf16().take(dst.len().saturating_sub(1)).enumerate() {
        dst[i] = c;
        n = i + 1;
    }
    dst[n] = 0;
}

/// (this program, its data folder). The program only runs from claude-api-cost's data folder,
/// where `claude-api-cost start` copies it, so the sandbox is only ever given access to that.
pub fn locations() -> Option<(PathBuf, PathBuf)> {
    let exe = std::env::current_exe().ok()?;
    let dir = exe.parent()?.to_path_buf();
    dir.file_name()?.to_str()?.eq_ignore_ascii_case(DATA_DIR_NAME).then_some((exe, dir))
}

pub fn now() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

/// A Unix time in this computer's time zone.
pub fn local(epoch: i64) -> Local {
    let ticks = (i128::from(epoch) * 10_000_000 + 116_444_736_000_000_000).clamp(0, i128::from(i64::MAX)) as u64;
    let ft = FILETIME { dwLowDateTime: ticks as u32, dwHighDateTime: (ticks >> 32) as u32 };
    // SAFETY: plain structs, valid pointers.
    unsafe {
        let mut utc: SYSTEMTIME = std::mem::zeroed();
        let mut loc: SYSTEMTIME = std::mem::zeroed();
        if FileTimeToSystemTime(&ft, &mut utc) == 0 || SystemTimeToTzSpecificLocalTime(std::ptr::null(), &utc, &mut loc) == 0 {
            return model::utc(epoch);
        }
        Local { year: i32::from(loc.wYear), month: u32::from(loc.wMonth), day: u32::from(loc.wDay),
                hour: u32::from(loc.wHour), minute: u32::from(loc.wMinute) }
    }
}

/// A small JSON file from the data folder; None if missing, too big or malformed.
pub fn read_json(path: &Path) -> Option<Value> {
    if std::fs::metadata(path).ok()?.len() > 64 * 1024 {
        return None;
    }
    json::parse(&std::fs::read_to_string(path).ok()?)
}
