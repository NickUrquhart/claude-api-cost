//! claude-api-cost's Windows notification-area ("tray") icon.
//!
//! It shows your plan's usage limits, colour-coded, and this billing cycle's cost at API
//! prices. It only reads two small files that claude-api-cost writes in the `status` folder
//! inside its data folder: limits.json (what Claude Code reports to its status line) and
//! summary.json.
//!
//! It runs in a Windows AppContainer sandbox with no capabilities: Windows itself stops it
//! from using the network and from reading anything outside that status folder, which it can
//! only read (not the usage history, settings or report beside it). A tiny helper outside the sandbox starts it, restarts it if it crashes, and
//! opens the report when you click "Open Report"; that is all the helper does.

#![cfg_attr(windows, windows_subsystem = "windows")]
// Off Windows only the tests use the shared code.
#![cfg_attr(not(windows), allow(dead_code))]

mod frame;
mod json;
mod model;
mod raster;
#[cfg(windows)]
mod win;

fn main() {
    #[cfg(windows)]
    std::process::exit(win::main());
    #[cfg(not(windows))]
    {
        eprintln!("claude-api-cost-tray runs on Windows only");
        std::process::exit(2);
    }
}
