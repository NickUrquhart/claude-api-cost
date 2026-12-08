//! `--selftest`: proves, on this PC, that Windows keeps the reader in its sandbox. The checks run
//! inside the sandbox and each one tries something that must fail (going online, reading your
//! user folder, reading the data folder itself, writing to the status folder, starting a program)
//! or must work (reading the status folder, the time zone).

use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::time::Duration;

use windows_sys::Win32::Foundation::HANDLE;

use super::reader::write_all;
use super::sandbox;
use super::util::{local, now};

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
    let status = sandbox::status_dir(dir);
    check("can read its status folder",
          std::fs::read(status.join(PROBE)).map(|_| "yes".to_string()).map_err(|e| e.to_string()));
    // Everything else in the data folder (usage history, settings, report) is out of reach. The
    // probe file the helper put there is a stand-in for them, and must exist for "not found" to
    // mean anything, so it is read, not just listed.
    check("cannot read the rest of the data folder", denied(std::fs::read(dir.join(PROBE))));
    check("cannot list the data folder", denied(std::fs::read_dir(dir)));
    let w = std::fs::write(status.join(WRITE_PROBE), b"x");
    if w.is_ok() {
        let _ = std::fs::remove_file(status.join(WRITE_PROBE));
    }
    check("cannot change its status folder", denied(w));
    let w = std::fs::write(dir.join(WRITE_PROBE), b"x");
    if w.is_ok() {
        let _ = std::fs::remove_file(dir.join(WRITE_PROBE));
    }
    check("cannot change the data folder", denied(w));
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
    let cmd = std::env::var_os("SystemRoot").map(|r| Path::new(&r).join("System32").join("cmd.exe"));
    check("cannot start other programs", match cmd.map(|c| std::process::Command::new(c).args(["/c", "exit"]).spawn()) {
        Some(Err(e)) => Ok(format!("refused by Windows ({e})")),
        Some(Ok(mut child)) => {
            let _ = child.kill();
            Err("a program was started".into())
        }
        None => Err("SystemRoot is not set".into()),
    });
    let t = local(now());
    check("can read the time zone", Ok(format!("local time {:02}:{:02}", t.hour, t.minute)));

    let mut text = lines.join("\n");
    text.push('\n');
    write_all(pipe, text.as_bytes());
    if ok { 0 } else { 1 }
}
