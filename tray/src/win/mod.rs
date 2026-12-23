//! Windows side. Two processes, both this program:
//!
//!   helper (outside the sandbox)  draws the notification-area icon, its menu and the report window from
//!                                 display text it is sent. Reads no data files.
//!   reader (inside the sandbox)   reads status\limits.json, summary.json and report.json and sends the display text.
//!
//! Windows doesn't let a sandboxed program put an icon in the notification area, hence the split.
//!
//!   claude-api-cost-tray.exe              start (what runs at sign-in)
//!   claude-api-cost-tray.exe --report     show the report window, in the tray that is running or else this one
//!   claude-api-cost-tray.exe --take-over  internal: an updated build, started by the old one with the report open
//!   claude-api-cost-tray.exe --selftest   prove the sandbox on this PC; prints a report, exit 0 if all is well
//!   claude-api-cost-tray.exe --sandboxed  internal: the reader, started by the helper

mod launcher;
mod reader;
mod sandbox;
mod selftest;
mod tray;
mod util;
mod window;

use launcher::Start;

pub fn main() -> i32 {
    // A panic is caught where it matters (tray::wndproc, launcher::supervise_always) or ends
    // the process. Either way, print nothing: there is no console, and a message could quote
    // display text.
    std::panic::set_hook(Box::new(|_| {}));
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        None => launcher::run(Start::Quiet),
        Some("--report") => launcher::run(Start::Report),
        Some("--take-over") => launcher::run(Start::TakeOver),
        Some("--selftest") => launcher::run(Start::Selftest),
        Some("--sandboxed") => {
            // Refuse to read anything outside the sandbox, whoever starts it with this flag.
            if !sandbox::in_app_container() {
                return 3;
            }
            let Some(pipe) = args.get(1).and_then(|s| s.parse::<usize>().ok()) else { return 2 };
            let Some((_exe, dir)) = util::locations() else { return 2 };
            if args.get(2).map(String::as_str) == Some("--selftest") {
                selftest::child(pipe as _, &dir)
            } else {
                reader::run(pipe as _, &dir)
            }
        }
        _ => 2,
    }
}
