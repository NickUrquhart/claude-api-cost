//! Windows side: the launcher (outside the sandbox) and the tray (inside it).
//!
//!   claude-api-cost-tray.exe              start the tray (what runs at sign-in)
//!   claude-api-cost-tray.exe --selftest   prove the sandbox on this PC; prints a report, exit 0 if all is well
//!   claude-api-cost-tray.exe --sandboxed  internal: the tray itself, started by the launcher

mod launcher;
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
            // Refuse to run the tray outside the sandbox, whoever starts it with this flag.
            if !sandbox::in_app_container() {
                return 3;
            }
            let pipe = args.get(1).and_then(|s| s.parse::<usize>().ok());
            let parent = args.get(2).and_then(|s| s.parse::<u32>().ok());
            let Some((_exe, dir)) = util::locations() else { return 2 };
            match (pipe, args.get(3).map(String::as_str)) {
                (Some(p), Some("--selftest")) => selftest::child(p as _, &dir),
                (Some(p), None) => tray::run(&dir, p as _, parent.unwrap_or(0)),
                _ => 2,
            }
        }
        _ => 2,
    }
}
