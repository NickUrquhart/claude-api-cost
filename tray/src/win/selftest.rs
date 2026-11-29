//! `--selftest`: proves, on this PC, that Windows keeps the tray in its sandbox. The checks run
//! inside the sandbox and each one tries something that must fail (going online, reading your
//! user folder, writing to the data folder) or must work (reading the data folder, the icon).

use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::ptr::null_mut;
use std::time::Duration;

use windows_sys::Win32::Foundation::HANDLE;
use windows_sys::Win32::Storage::FileSystem::WriteFile;

use super::{sandbox, tray};

pub const PROBE: &str = "selftest-probe.txt";
pub const WRITE_PROBE: &str = "selftest-write.tmp";

pub fn line(name: &str, r: Result<String, String>) -> String {
    match r {
        Ok(d) => format!("PASS {name}: {d}"),
        Err(d) => format!("FAIL {name}: {d}"),
    }
}

fn denied<T>(what: std::io::Result<T>) -> Result<String, String> {
    match what {
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => Ok("access denied by Windows".into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok("not on this PC, so nothing to see".into()),
        Err(e) => Err(format!("failed, but not with access denied: {e}")),
        Ok(_) => Err("it was allowed".into()),
    }
}

pub fn child(pipe: HANDLE, dir: &Path) -> i32 {
    let mut lines = Vec::new();
    let mut ok = true;
    let mut check = |name: &str, r: Result<String, String>| {
        ok &= r.is_ok();
        lines.push(line(name, r));
    };

    check("runs inside an AppContainer sandbox",
          if sandbox::in_app_container() { Ok("yes".into()) } else { Err("no".into()) });
    check("can read its data folder",
          std::fs::read(dir.join(PROBE)).map(|_| "yes".to_string()).map_err(|e| e.to_string()));
    let w = std::fs::write(dir.join(WRITE_PROBE), b"x");
    if w.is_ok() {
        let _ = std::fs::remove_file(dir.join(WRITE_PROBE));
    }
    check("cannot change its data folder", denied(w));
    match std::env::var_os("USERPROFILE") {
        Some(home) => {
            let home = Path::new(&home);
            check("cannot see your user folder", denied(std::fs::read_dir(home)));
            check("cannot see your Documents", denied(std::fs::read_dir(home.join("Documents"))));
            check("cannot see Claude Code's folder", denied(std::fs::read_dir(home.join(".claude"))));
        }
        None => check("cannot see your user folder", Err("USERPROFILE is not set".into())),
    }
    let net = TcpStream::connect_timeout(&SocketAddr::from(([1, 1, 1, 1], 443)), Duration::from_secs(5));
    check("cannot go online", match net {
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => Ok("blocked by Windows".into()),
        Err(e) => Err(format!("failed, but not because Windows blocked it (is this PC offline?): {e}")),
        Ok(_) => Err("a connection to the internet was allowed".into()),
    });
    check("can show its notification-area icon", tray::probe());

    let mut text = lines.join("\n");
    text.push('\n');
    let bytes = text.as_bytes();
    let mut done = 0usize;
    while done < bytes.len() {
        let mut n = 0u32;
        // SAFETY: writing our report to the inherited pipe.
        let w = unsafe { WriteFile(pipe, bytes[done..].as_ptr(), (bytes.len() - done) as u32, &mut n, null_mut()) };
        if w == 0 || n == 0 {
            break;
        }
        done += n as usize;
    }
    if ok { 0 } else { 1 }
}
