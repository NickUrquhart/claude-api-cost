//! Whether to run Python, wait, or clean up. Nothing here starts a program, so it is tested on any system.

use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::time::{Duration, SystemTime};

/// Empty; its age is how long Python has been missing (windows.PY_MARKER).
pub const MARKER: &str = "python-missing-since";

#[derive(Debug, PartialEq, Eq)]
pub enum Step {
    Run,
    Wait,
    CleanUp,
}

/// Python is `<apps>\current\pythonw.exe`. Whether `<apps>` still holds a version with Python in it.
/// Anything unexpected counts as yes: that only makes the wait longer.
fn update_pending(pythonw: &Path) -> bool {
    let Some(apps) = pythonw.parent().and_then(Path::parent) else { return true };
    let entries = match fs::read_dir(apps) {
        Ok(e) => e,
        Err(e) => return e.kind() != ErrorKind::NotFound,
    };
    for entry in entries {
        let Ok(entry) = entry else { return true };
        if !entry.file_name().eq_ignore_ascii_case("current") && entry.path().join("pythonw.exe").is_file() {
            return true;
        }
    }
    false
}

pub fn next(pythonw: &Path, dir: &Path, grace: u64, pending: u64) -> Step {
    let marker = dir.join(MARKER);
    if pythonw.is_file() {
        let _ = fs::remove_file(&marker);
        return Step::Run;
    }
    let Ok(since) = fs::metadata(&marker).and_then(|m| m.modified()) else {
        let _ = fs::write(&marker, b"");
        return Step::Wait;
    };
    let wait = if update_pending(pythonw) { pending.max(grace) } else { grace };
    // A time in the future (the clock was changed) counts as just now.
    let missing = SystemTime::now().duration_since(since).unwrap_or(Duration::ZERO);
    if missing >= Duration::from_secs(wait) { Step::CleanUp } else { Step::Wait }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    struct Pc(PathBuf);

    impl Pc {
        fn new(name: &str) -> Self {
            let root = std::env::temp_dir().join(format!("claude-api-cost-job-{}-{name}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            fs::create_dir_all(root.join("data")).unwrap();
            Pc(root)
        }
        fn add_python(&self, version: &str) {
            let dir = self.0.join("python").join(version);
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join("pythonw.exe"), b"").unwrap();
        }
        fn missing_for(&self, seconds: u64) {
            let f = fs::File::create(self.marker()).unwrap();
            f.set_modified(SystemTime::now() - Duration::from_secs(seconds)).unwrap();
        }
        fn marker(&self) -> PathBuf {
            self.0.join("data").join(MARKER)
        }
        fn next(&self) -> Step {
            next(&self.0.join("python").join("current").join("pythonw.exe"), &self.0.join("data"), 600, 604_800)
        }
    }

    impl Drop for Pc {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn python_there_runs_and_forgets_that_it_was_missing() {
        let pc = Pc::new("there");
        pc.add_python("current");
        pc.missing_for(9_999_999);
        assert_eq!(pc.next(), Step::Run);
        assert!(!pc.marker().exists());
    }

    #[test]
    fn removed_python_is_noted_then_cleaned_up_after_the_grace_period() {
        let pc = Pc::new("removed");
        assert_eq!(pc.next(), Step::Wait);
        assert!(pc.marker().exists());
        assert_eq!(pc.next(), Step::Wait);
        pc.missing_for(601);
        assert_eq!(pc.next(), Step::CleanUp);
        fs::create_dir_all(pc.0.join("python").join("3.15.3")).unwrap(); // emptied by Scoop: not a version
        assert_eq!(pc.next(), Step::CleanUp);
    }

    #[test]
    fn an_interrupted_update_is_not_a_removal() {
        let pc = Pc::new("update");
        pc.add_python("3.15.3");
        pc.missing_for(3600);
        assert_eq!(pc.next(), Step::Wait);
        pc.missing_for(604_900); // but not for ever
        assert_eq!(pc.next(), Step::CleanUp);
    }

    #[test]
    fn a_changed_clock_never_cleans_up() {
        let pc = Pc::new("clock");
        let f = fs::File::create(pc.marker()).unwrap();
        f.set_modified(SystemTime::now() + Duration::from_secs(86_400)).unwrap();
        assert_eq!(pc.next(), Step::Wait);
    }
}
