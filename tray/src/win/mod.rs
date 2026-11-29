//! Windows side. Two processes, both this program:
//!
//!   helper (outside the sandbox)  draws the notification-area icon and its menu from display text
//!                                 it is sent, and opens the report. Reads no data files.
//!   reader (inside the sandbox)   reads limits.json and summary.json and sends the display text.
//!
//! Windows doesn't let a sandboxed program put an icon in the notification area, hence the split.
//!
//!   claude-api-cost-tray.exe              start (what runs at sign-in)
//!   claude-api-cost-tray.exe --selftest   prove the sandbox on this PC; prints a report, exit 0 if all is well
//!   claude-api-cost-tray.exe --sandboxed  internal: the reader, started by the helper

mod launcher;
mod reader;
mod sandbox;
mod selftest;
mod tray;
mod util;

pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        None => launcher::run(false),
        Some("--selftest") => launcher::run(true),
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
