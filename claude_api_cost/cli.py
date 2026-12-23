"""Command-line interface: `claude-api-cost <command>` (or `python -m claude_api_cost`)."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import time
from pathlib import Path

from . import __version__, config, files
from .timeutil import parse_ts, to_iso, utcnow

ERROR_NAME = config.ERROR_NAME


class _Lazy:
    """A module loaded the first time it is used.

    The status line runs after every Claude Code reply and the refresh every minute, and most of
    their time went on loading modules those commands never use (HTTP, plist and zip handling)."""

    def __init__(self, name: str, package: str | None = None):
        self._name, self._package = name, package

    def _load(self):
        return importlib.import_module(self._name, self._package)

    def __getattr__(self, attr):
        return getattr(self._load(), attr)


(background, chat_export, claude_code, cycles, dashboard, db, limits, live, pricing, report, sources, uninstall,
 updates) = _OURS = tuple(_Lazy(f".{name}", __package__) for name in (
     "background", "chat_export", "claude_code", "cycles", "dashboard", "db", "limits", "live", "pricing",
     "report", "sources", "uninstall", "updates"))
sqlite3, subprocess, traceback, webbrowser = (_Lazy(n) for n in ("sqlite3", "subprocess", "traceback", "webbrowser"))


def load_everything() -> None:
    """Load every module now: before an update replaces the program's files under this process, and for
    `--version`, which the installers run to check that a new copy is complete and works."""
    for module in _OURS:
        module._load()


_OPEN: list = []  # database connections, closed when the command ends (Windows can't delete open files)


def _is_ours(ddir: Path) -> bool:
    """True if the folder holds only files this tool writes (the same test delete-data and uninstall use)."""
    try:
        uninstall.check_data_folder(ddir)
    except (ValueError, OSError):
        return False
    return True


def _positive_int(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 1 or more")
    return n


def _ctx(args):
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    existed = ddir.exists()
    ddir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not existed or not args.data_dir or _is_ours(ddir):
        os.chmod(ddir, 0o700)  # usage data is private: owner only
    elif os.name != "nt" and ddir.stat().st_mode & 0o022:
        # Someone else's folder (e.g. --data-dir ~/Documents) keeps its permissions, but not one that
        # other users can write to: they could swap the files this tool writes there.
        raise ValueError(f"{ddir} can be changed by other users: choose a private folder for --data-dir")
    cfg = config.load_config(ddir)
    con = db.connect(ddir / "usage.sqlite")
    _OPEN.append(con)
    return ddir, cfg, con


def _windows(cfg, now=None):
    tz = cycles.get_tz(cfg["timezone"])
    wins = cycles.recent(now or utcnow(), int(cfg["cycle_start_day"]), tz, int(cfg["keep_cycles"]))
    return tz, wins


def _prune(con, cfg) -> int:
    """Delete usage older than the kept billing cycles."""
    _tz, wins = _windows(cfg)
    return db.prune(con, to_iso(wins[-1][0]))


def _retention_warning() -> str | None:
    """Claude Code deletes transcripts after cleanupPeriodDays (default 30)."""
    p = config.claude_home() / "settings.json"
    days = None
    try:
        days = json.loads(p.read_text(encoding="utf-8")).get("cleanupPeriodDays")
    except (OSError, ValueError, AttributeError):
        pass
    if isinstance(days, bool) or not isinstance(days, (int, float)):
        days = None  # absent, or not a number: Claude Code's default applies
    if days is None or days < 60:
        return (f"Claude Code deletes transcripts older than {days or 30} days. This tool keeps what it has already "
                "read (the background job reads new usage every minute), so only usage from before it was set up is "
                f'lost. To keep the transcripts themselves longer, set "cleanupPeriodDays" in {p}.')
    return None


def cmd_init(args):
    ddir, cfg, con = _ctx(args)
    p = config.write_default_config(ddir)
    pricing.load_history(ddir)
    print(f"Data folder:   {ddir}\nConfig:        {p}\nPrice history: {pricing.history_path(ddir)}\n"
          f"Database:      {ddir / 'usage.sqlite'}")
    print("Claude Code folders found:", ", ".join(str(d) for d, _ in config.claude_code_sources(cfg)) or "none")
    cfg = config.load_config(ddir)
    sub = cfg.get("subscription") or {}
    if not sub.get("usd_per_month"):
        plan = sub.get("plan") or config.detect_claude_plan()
        print(f"Plan: {plan or 'not detected'}. To compare with what you pay, set subscription.usd_per_month "
              f"in {p} (e.g. 20 for Pro billed monthly).")
    return 0


def cmd_update_prices(args):
    ddir, _cfg, _con = _ctx(args)
    changes, warnings = pricing.update_prices(ddir)
    for c in changes:
        print(c)
    if not changes:
        print("Prices unchanged.")
    for w in warnings:
        print("WARNING (prices not updated from this source):", w, file=sys.stderr)
    return 1 if warnings else 0


def cmd_scan(args):
    _ddir, cfg, con = _ctx(args)
    sources = [(Path(args.path).expanduser(), args.account or cfg["default_account"])] if args.path \
        else config.claude_code_sources(cfg)
    if not sources:
        print("No Claude Code transcript folder found (looked in ~/.claude/projects). Use --path.")
        return 1
    for path, account in sources:
        if not path.is_dir():
            print(f"Skipping missing folder {path}")
            continue
        recs, stats, new = claude_code.refresh_source(con, path, account, _windows(cfg)[1][-1][0].timestamp(), full=True)
        print(f"{path} [{account}]: {stats['files']} files, {len(recs)} API responses, {new} new"
              + (f", {stats['bad_lines']} unreadable lines skipped" if stats["bad_lines"] else ""))
    _prune(con, cfg)
    _report_is_stale(con)
    w = _retention_warning()
    if w:
        print("NOTE:", w)
    return 0


def cmd_import_chat(args):
    _ddir, cfg, con = _ctx(args)
    convs = chat_export.load_conversations(Path(args.file).expanduser())
    model = args.model or cfg["chat_default_model"]
    try:
        chat_export.api_key()  # fail before asking anything if there is no usable key
    except chat_export.ChatApiError as exc:
        print(exc, file=sys.stderr)
        return 1
    n_msgs, n_chars = chat_export.upload_summary(convs)
    print(f"To estimate tokens, the text of up to {n_msgs:,} messages ({n_chars:,} characters, including "
          "attachment text in the export) will be sent to Anthropic's token-counting endpoint "
          f"({chat_export.COUNT_URL}), using your own API key from {chat_export.KEY_VAR}.\n"
          "Anthropic receives and processes that text; counting is free. Only token counts are kept here: "
          "no message text, conversation titles or hashes are stored.")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Not asking for confirmation without a terminal. Re-run with --yes to agree.", file=sys.stderr)
            return 1
        if not _confirm("Send this text to Anthropic?"):
            print("Nothing sent.")
            return 1
    counter = chat_export.TokenCounter(con)

    def progress(i, n):
        if i % 25 == 0 or i == n:
            print(f"  counted {i}/{n} conversations", file=sys.stderr)

    since = to_iso(_windows(cfg)[1][-1][0])
    try:
        recs, stats = chat_export.build_records(convs, args.account or cfg["default_account"], model, counter,
                                                progress, since=since)
    except chat_export.ChatApiError as exc:
        print(f"Stopped: {exc} Counts so far are kept; run it again to carry on.", file=sys.stderr)
        return 1
    new = db.upsert_usage(con, recs)
    _prune(con, cfg)
    _report_is_stale(con)
    print(f"{stats['conversations']} conversations, {stats['assistant_replies']} replies, {new} new records.")
    if stats["model_assumed"]:
        print(f"NOTE: the export did not name the model for {stats['model_assumed']} conversations; "
              f"assumed {model} (set chat_default_model in config.json or use --model).")
    if stats["missing_attachments"]:
        print(f"NOTE: {stats['missing_attachments']} attachments/files had no text in the export and "
              "are not counted.")
    if stats["skipped_messages"]:
        print(f"NOTE: {stats['skipped_messages']} replies lacked an id or timestamp and were skipped.")
    return 0


def cmd_merge_db(args):
    _ddir, cfg, con = _ctx(args)
    print(f"{db.merge_db(con, Path(args.file).expanduser())} new records merged.")
    _prune(con, cfg)
    _report_is_stale(con)
    return 0


def cmd_report(args):
    ddir, cfg, con = _ctx(args)
    book = pricing.PriceBook(pricing.load_history(ddir))
    tz = cycles.get_tz(cfg["timezone"])
    rows = con.execute("SELECT * FROM usage").fetchall()
    data = report.build(rows, book, int(cfg["cycle_start_day"]), tz, args.account, args.by)[
        : args.cycles or int(cfg["keep_cycles"])]
    if args.csv:
        Path(args.csv).expanduser().write_text(report.render_csv(data), encoding="utf-8", newline="")
        print(f"CSV written to {args.csv}")
    else:
        print(report.render_text(data, book, cfg))
        hist = book.hist
        last = hist.get("last_successful_check")
        if not last or (utcnow() - parse_ts(last)).days >= 7:
            print(f"NOTE: prices last confirmed against Anthropic's pages: {last or 'never (seed data only)'}."
                  " Run `claude-api-cost update-prices`.")
    return 0


def _updates_mode(cfg: dict) -> str:
    mode = cfg.get("updates")
    return mode if mode in ("notify", "auto", "off") else "notify"


def _check_for_update(con) -> bool:
    """Record the latest released version. True if the answer changed."""
    db.set_meta(con, "update_checked", to_iso(utcnow()))
    try:
        latest = updates.latest_version()
    except Exception as exc:  # a flaky connection must never stop the report from refreshing
        db.set_meta(con, "update_error", sources.redact(str(exc))[:300])
        return False
    db.set_meta(con, "update_checked_ok", to_iso(utcnow()))
    db.set_meta(con, "update_error", "")
    if latest == db.get_meta(con, "update_latest"):
        return False
    db.set_meta(con, "update_latest", latest)
    return True


def _auto_update(con) -> bool:
    """Install a newer release ("updates": "auto"). At most one try a day for each version."""
    latest = db.get_meta(con, "update_latest")
    if not updates.is_newer(latest):
        return False
    version, _, when = (db.get_meta(con, "update_tried") or "").partition(" ")
    if version == latest and _hours_since(when or None) < 20:
        return False
    db.set_meta(con, "update_tried", f"{latest} {to_iso(utcnow())}")
    try:
        updates.install(latest)
    except Exception as exc:  # never allowed to stop the report from refreshing
        db.set_meta(con, "update_failed", latest)
        db.set_meta(con, "update_error", sources.redact(str(exc))[:300])
    else:
        db.set_meta(con, "update_failed", "")
    return True


SCRUBBED_NOTE_HOURS = 24 * 7


def _scrub_update_source(con) -> list[str]:
    """Remove a token from the recorded update source (Linux), and keep telling about it for a week."""
    # The installers refuse a token, so only an old install can have one: looking once a day will do.
    if _hours_since(db.get_meta(con, "source_checked")) >= 24:
        try:
            if updates.scrub_recorded_source():
                db.set_meta(con, "source_scrubbed", to_iso(utcnow()))
            db.set_meta(con, "source_checked", to_iso(utcnow()))
        except Exception:
            pass  # never allowed to stop the report from refreshing
    when = db.get_meta(con, "source_scrubbed")
    return [updates.SCRUBBED] if when and _hours_since(when) < SCRUBBED_NOTE_HOURS else []


def _update_notice(cfg: dict, con) -> dict | None:
    """What the menu bar app and tray show about a newer release, if there is one."""
    latest = db.get_meta(con, "update_latest")
    if _updates_mode(cfg) == "off" or not latest or latest == __version__ or not updates.is_newer(latest):
        return None
    return {"version": latest, "state": "failed" if db.get_meta(con, "update_failed") == latest else "available"}


def update_text(notice: dict) -> str:
    if notice["state"] == "failed":
        return f"Updating to {notice['version']} didn't work. Run: claude-api-cost update"
    return f"Update available: {notice['version']}. Run: claude-api-cost update"


def _hours_since(iso: str | None) -> float:
    return (utcnow() - parse_ts(iso)).total_seconds() / 3600 if iso else float("inf")


def write_report(ddir: Path, cfg: dict, con, notes: list[str]) -> Path:
    """Write the single live report covering the kept cycles (replaced in place), and the menu's summary."""
    now = utcnow()
    tz, wins = _windows(cfg, now)
    book = pricing.PriceBook(pricing.load_history(ddir))
    rows = con.execute("SELECT * FROM usage WHERE ts >= ?", (to_iso(wins[-1][0]),)).fetchall()
    day = int(cfg["cycle_start_day"])
    notice = _update_notice(cfg, con)
    if notice:
        notes = [update_text(notice), *notes]
    built = report.build_all(rows, book, day, tz)
    doc = dashboard.document(wins, built["model"], built["project"], book, cfg, now, tz, notes)
    out = live.write(ddir, doc, int(cfg["refresh_seconds"]))
    summary = dashboard.current_summary(wins, built["model"], cfg, now)
    if notice:
        summary["update"] = notice
    limits.write_status(ddir, limits.SUMMARY, json.dumps(summary, sort_keys=True) + "\n")
    return out


def _refresh(args) -> int:
    ddir, cfg, con = _ctx(args)
    with db.refresh_lock(ddir) as mine:
        if not mine:  # the previous minute's refresh is still running: it does this work
            if args.verbose:
                print("Another refresh is already running; nothing to do.")
            return 0
        return _refresh_locked(args, ddir, cfg, con)


def _scan_signature(sources, since: float) -> str:
    """What the transcripts in the window look like now: file count, total size and newest change.

    The newest change alone misses files restored or copied in with older timestamps."""
    sig = [claude_code.transcript_signature(p, since) for p, _a in sources]
    return repr((sum(s[0] for s in sig), sum(s[1] for s in sig), max((s[2] for s in sig), default=0.0)))


def _report_inputs(ddir: Path, cfg: dict) -> str:
    """What the page depends on besides usage: this version, the settings, the prices and the day. (Usage
    added by hand, with scan, import-chat or merge-db, clears the saved copy: see _report_is_stale.)"""
    tz, _wins = _windows(cfg)
    today = utcnow().astimezone(tz).date()
    stamps = []
    for p in (config.config_path(ddir), pricing.history_path(ddir)):
        try:
            st = p.stat()
            stamps.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamps.append(None)
    return repr((__version__, today.isoformat(), *stamps))


def _report_is_stale(con) -> None:
    """Have the next refresh rewrite the page, instead of within ten minutes."""
    db.set_meta(con, "report_inputs", "")


def _needs_full_read(con, sources, since: float) -> set[str]:
    """Transcript folders whose files must be read again from the start, because of a changed setting: a
    longer window brings back usage that was pruned, and a new account label applies to usage already read."""
    try:
        before = json.loads(db.get_meta(con, "scanned_settings") or "{}")
        accounts, start = before["accounts"], float(before["since"])
    except (ValueError, KeyError, TypeError):
        return set()  # first run of this version: nothing to compare with
    return {str(p) for p, a in sources if since < start or accounts.get(str(p), a) != a}


def _refresh_locked(args, ddir: Path, cfg: dict, con) -> int:
    out = live.path(ddir)
    changed = args.force or not out.exists() or db.get_meta(con, "report_inputs") != _report_inputs(ddir, cfg)
    # Prices: check at most daily; after a failed check, retry hourly.
    hist = pricing.load_history(ddir)
    if _hours_since(hist.get("last_successful_check")) >= 20 and _hours_since(hist.get("last_checked")) >= 1:
        _changes, warnings = pricing.update_prices(ddir)
        db.set_meta(con, "price_warnings", json.dumps(warnings))
        changed = True
    notes = [f"Prices could not be checked: {w}" for w in json.loads(db.get_meta(con, "price_warnings") or "[]")]
    notes += _scrub_update_source(con)
    # New release: ask at most daily; after a failed check, every 6 hours.
    mode = _updates_mode(cfg)
    if mode != "off" and _hours_since(db.get_meta(con, "update_checked_ok")) >= 20 \
            and _hours_since(db.get_meta(con, "update_checked")) >= 6:
        changed |= _check_for_update(con)
    # Claude Code: rescan only when a transcript in the kept window has changed.
    since = _windows(cfg)[1][-1][0].timestamp()
    sources = [(p, a) for p, a in config.claude_code_sources(cfg) if p.is_dir()]
    signature = _scan_signature(sources, since)
    if changed or signature != db.get_meta(con, "scanned_signature"):
        reread = _needs_full_read(con, sources, since)
        for path, account in sources:
            claude_code.refresh_source(con, path, account, since, full=str(path) in reread)
        db.set_meta(con, "scanned_settings", json.dumps({"since": since, "accounts": {str(p): a for p, a in sources}}))
        db.set_meta(con, "scanned_signature", signature)
        changed = True
    try:  # housekeeping after an upgrade; never allowed to stop the report from refreshing
        if sys.platform == "win32":
            from . import windows
            windows.sync(windows.scoop_install(), ddir)
        elif sys.platform.startswith("linux"):
            from . import linux
            linux.sync(linux.linux_install(), ddir)
        else:
            hb = uninstall.homebrew_install()
            if sys.platform == "darwin":
                background.sync_jobs(hb["prefix"] if hb else None, ddir)
            seen = db.get_meta(con, "menubar_app")
            now_seen = background.restart_menubar_if_updated(seen, hb["prefix"] if hb else None)
            if now_seen and now_seen != seen:
                db.set_meta(con, "menubar_app", now_seen)
    except Exception as exc:
        notes.append(f"Background job upkeep failed: {exc}")
    # Last, because it replaces the program this process is running from.
    if mode == "auto":
        load_everything()  # the rest of this refresh must not load files of the new version
        changed |= _auto_update(con)
    # Otherwise rewrite every 10 minutes anyway, so the projection and cycle roll-over stay current.
    out = live.path(ddir)  # again: the upkeep above can have changed whether an app shows it
    if not changed and out.exists() and time.time() - out.stat().st_mtime < 600:
        return 0
    _prune(con, cfg)
    inputs = _report_inputs(ddir, cfg)  # before writing: an edit made meanwhile is seen next time
    write_report(ddir, cfg, con, notes)
    db.set_meta(con, "report_inputs", inputs)
    if args.verbose:
        print(f"Report updated: {out}")
    return 0


def _exit_on_sigterm():
    """Stopping the job, signing out and shutting down send SIGTERM, which ends Python on the spot. Exit
    normally instead, so that half-written and temporary files are removed. Returns what undoes this."""
    if sys.platform == "win32":
        return lambda: None
    import signal
    try:
        old = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    except ValueError:  # not in the main thread
        return lambda: None
    return lambda: signal.signal(signal.SIGTERM, old or signal.SIG_DFL)


def cmd_refresh(args):
    restore = _exit_on_sigterm()
    try:
        return _refresh_recorded(args)
    finally:
        restore()


def _refresh_recorded(args) -> int:
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    err = ddir / ERROR_NAME
    try:
        rc = _refresh(args)
    except Exception:
        # Scheduled runs have no terminal: keep only the latest failure, in one file.
        if ddir.is_dir():
            files.write_atomic(err, f"{utcnow():%Y-%m-%d %H:%M:%S} UTC\n{traceback.format_exc()}")
        raise
    err.unlink(missing_ok=True)
    return rc


def cmd_update(args):
    """Install the newest release of this tool (only this tool)."""
    source = Path(args.source).expanduser() if args.source else None
    if updates.scrub_recorded_source():
        print(updates.SCRUBBED, file=sys.stderr)
    try:
        if source is not None:
            if sys.platform != "win32":
                print("--from is only for Windows (release files for Scoop); here run: claude-api-cost update",
                      file=sys.stderr)
                return 2
            latest = updates.source_version(source)
        else:
            latest = updates.latest_version()
    except updates.CheckFailed as exc:
        print(f"Couldn't find out the latest version: {exc}", file=sys.stderr)
        return 1
    except updates.UpdateFailed as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not updates.is_newer(latest):
        print(f"You have the latest version: {__version__} (latest release: {latest}).")
        return 0
    if args.check:
        print(f"Update available: {latest} (you have {__version__}). Run: claude-api-cost update")
        return 0
    print(f"Updating claude-api-cost from {__version__} to {latest} ...", flush=True)
    try:
        updates.install(latest, source, quiet=False)
    except (updates.UpdateFailed, OSError, subprocess.SubprocessError) as exc:
        print(f"Update failed: {sources.redact(str(exc))}", file=sys.stderr)
        return 1
    extra = {"win32": ", the report and the tray icon", "darwin": ", the report and the menu bar app"}.get(
        sys.platform, " and the report")
    print(f"Updated to {latest}. The background job{extra} switch over within a minute.")
    return 0


def cmd_open(args):
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    out = live.path(ddir)
    if not out.exists():
        args.force, args.verbose = True, False
        cmd_refresh(args)
    if live.shown_by_app(ddir):
        if live.open_in_app(ddir):
            return 0
        print("The app could not be opened. If it was updated just now, try again in a minute. To see the figures here:\n"
              "claude-api-cost report. For a page in the browser instead of the app: claude-api-cost start --no-menubar")
        return 1
    print(out)
    if not webbrowser.open(out.as_uri()):
        print("No browser could be started from here. Open that file yourself, or use: claude-api-cost report")
        return 1
    return 0


# What the background job's code raises when the system refuses (the rest are ValueError and OSError,
# which main() already reports on one line).
def _is_job_error(exc: Exception) -> bool:
    return isinstance(exc, (RuntimeError, subprocess.SubprocessError))


def _job_failed(exc: Exception) -> int:
    print(f"Error: {exc if isinstance(exc, RuntimeError) else _describe(exc)}", file=sys.stderr)
    return 1


def _stop_background(ddir: Path) -> list[str]:
    if sys.platform == "win32":
        from . import windows
        return windows.stop(ddir)
    if sys.platform.startswith("linux"):
        from . import linux
        return linux.stop(ddir)
    return background.stop(ddir)


def _background_set_up(ddir: Path) -> bool:
    """Is a background job (or our status line setting) in place that depends on this data folder?
    Only for the default folder, or one holding a launcher (Linux and Windows jobs run it from there)."""
    if ddir != config.data_dir() and not (ddir / "launcher.py").exists():
        return False
    if sys.platform == "win32":
        from . import windows
        running = windows.is_running()
    elif sys.platform.startswith("linux"):
        from . import linux
        running = linux.is_running()
    else:
        running = background.is_running()
    return running or background.statusline_is_ours()


def cmd_delete_data(args):
    """Delete the data folder. The background job runs from it (the launcher on Linux and Windows) or
    would recreate it (macOS), and the status line setting's saved original lives in it, so a job
    left running would fail every minute or quietly refill the folder. So the job and the status line
    setting are stopped first, which the question says, and the folder is deleted last."""
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    if not ddir.exists():
        print(f"Nothing to delete: {ddir} does not exist.")
        return 0
    uninstall.check_data_folder(ddir)  # refuse up front, before anything is stopped
    stopping = _background_set_up(ddir)
    question = f"Delete {ddir}: settings, usage data, price history and the report?"
    if stopping:
        question += " The background job and the Claude Code status line setting are stopped first."
    if not args.yes and not _confirm(question):
        print("Nothing deleted.")
        return 1
    try:
        if stopping:
            print("\n".join(_stop_background(ddir)))
    except Exception as exc:
        if not _is_job_error(exc):
            raise
        print("Nothing deleted.")
        return _job_failed(exc)
    uninstall.remove_data_folder(ddir)
    print(f"Deleted {ddir}." + (" To set up again: `claude-api-cost init`, then `claude-api-cost start`."
                                if stopping else ""))
    print("To remove the program too, use `claude-api-cost uninstall` instead.")
    return 0


def _confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def cmd_statusline(args):
    """Run by Claude Code after each reply. Never fails and never prints errors into Claude Code."""
    # Windows would otherwise use its legacy code page, and fail on a folder name outside it.
    for stream, errors in ((sys.stdout, None), (sys.stdin, "replace")):
        try:
            stream.reconfigure(encoding="utf-8", errors=errors)
        except (AttributeError, ValueError):
            pass
    try:
        session = json.loads(sys.stdin.read() or "{}")
        session = session if isinstance(session, dict) else {}
    except Exception:
        session = {}
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    try:
        limits.record(ddir, session.get("rate_limits"))
    except Exception:
        pass
    try:
        print(limits.status_text(session, ddir, colour=not os.environ.get("NO_COLOR")))
    except Exception:
        print("")
    return 0


def cmd_start(args):
    try:
        return _start(args)
    except Exception as exc:
        if not _is_job_error(exc):
            raise
        return _job_failed(exc)


def _start(args):
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    if sys.platform == "win32":
        from . import windows
        notes = windows.start(windows.scoop_install(), ddir, menubar=not args.no_menubar,
                              replace_statusline=args.replace_statusline)
    elif sys.platform.startswith("linux"):
        from . import linux
        notes = linux.start(linux.linux_install(), ddir, replace_statusline=args.replace_statusline)
    else:
        hb = uninstall.homebrew_install()
        notes = background.start(hb["prefix"] if hb else None, ddir, menubar=not args.no_menubar,
                                 replace_statusline=args.replace_statusline)
    print("\n".join(notes))
    if background.statusline_is_ours() and (not args.no_menubar or sys.platform.startswith("linux")):
        print("Your usage limits appear after your next Claude Code reply (terminal or IDE).")
    return 0


def cmd_stop(args):
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    try:
        print("\n".join(_stop_background(ddir)))
    except Exception as exc:
        if not _is_job_error(exc):
            raise
        return _job_failed(exc)
    return 0


def cmd_check_sandbox(args):
    """Windows: run the tray's self-test, which tries (inside its sandbox) what must be impossible."""
    if sys.platform != "win32":
        print("On macOS the menu bar app's sandbox is checked by macOS itself when it starts "
              "(see README: Privacy and security)." if sys.platform == "darwin" else
              "On Linux there is no tray program, so there is no sandbox to check.")
        return 0
    from . import windows
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    rc, text = windows.check_sandbox(ddir)
    print(text)
    return rc


def cmd_doctor(args):
    from . import doctor
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    return doctor.run(ddir)


def cmd_uninstall(args):
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    if sys.platform == "win32":
        from . import windows
        hb = windows.scoop_install()
        steps = uninstall.windows_plan(ddir, keep_data=args.keep_data, install=hb, keep_program=args.keep_program)
    elif sys.platform.startswith("linux"):
        from . import linux
        hb = linux.linux_install()
        steps = uninstall.linux_plan(ddir, keep_data=args.keep_data, install=hb)
    else:
        hb = uninstall.homebrew_install()
        steps = uninstall.plan(ddir, keep_data=args.keep_data, hb=hb or {})
    if not steps and hb is None and not ddir.exists():
        print("Nothing to remove here.")
    if steps:
        print("This removes:")
        for desc, _action in steps:
            print(f"  - {desc}")
        print("Claude Code's own files are only read by this tool, never changed, and are left as they are.")
        if not args.yes and not _confirm("Remove all of this?"):
            print("Nothing removed.")
            return 1
        problems = uninstall.run(steps)
        for p in problems:
            print(f"Could not remove {p}", file=sys.stderr)
        if problems:
            return 1
        if sys.platform.startswith("linux"):  # a cron line is the user's own file: say, don't edit
            from . import linux
            for note in linux.cron_advice(Path(hb["command"]) if hb and hb.get("command") else None):
                print(note)
        if args.keep_data and ddir.exists():
            print(f"Removed. Your data folder is kept: {ddir}")
        else:
            print("Removed." + (" Nothing is left behind." if hb else ""))
    if hb is None:
        manager = {"win32": "Scoop", "darwin": "Homebrew"}.get(sys.platform, "the Linux installer")
        print(f"This copy wasn't installed with {manager}; remove the program the way you installed it "
              "(e.g. pipx uninstall claude-api-cost, or python -m pip uninstall claude-api-cost).")
    return 0


def cmd_run(args):
    rc = cmd_update_prices(args)
    cmd_scan(args)
    cmd_report(args)
    return rc


def cmd_prices(args):
    ddir, _cfg, _con = _ctx(args)
    book = pricing.PriceBook(pricing.load_history(ddir))
    now = utcnow().isoformat()
    models = sorted({e["model"] for e in book.hist["model_prices"]})
    print(f"{'Model':<20}{'Prompt tier':>12}{'Input':>9}{'5m write':>10}{'1h write':>10}{'Cache hit':>11}"
          f"{'Output':>9}   USD per million tokens (current)")
    for m in models:
        for tier in sorted({e["tier_min_prompt_tokens"] for e in book.hist["model_prices"] if e["model"] == m}):
            r = book.rates(m, now, tier)
            print(f"{m:<20}{('>' + format(tier - 1, ',')) if tier else 'all':>12}{r.input:>9g}{r.cache_write_5m:>10g}"
                  f"{r.cache_write_1h:>10g}{r.cache_read:>11g}{r.output:>9g}"
                  + (f"   fast: {r.fast_input:g}/{r.fast_output:g}" if r.fast_input else ""))
    for name in sorted({e["name"] for e in book.hist["other_prices"]}):
        print(f"{name}: {book.other(name, now)}")
    print(f"Last successful check: {book.hist.get('last_successful_check') or 'never (seed data only)'}")
    return 0


def _describe(exc: Exception) -> str:
    """One line for an operational failure, e.g. 'Permission denied: /path' or 'database is locked'."""
    if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
        return "the usage database is busy (another claude-api-cost is using it); try again in a minute"
    if isinstance(exc, OSError) and exc.strerror:
        return f"{exc.strerror}: {exc.filename}" if exc.filename else exc.strerror
    return f"{type(exc).__name__}: {exc}"


class _Version(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        load_everything()
        print(f"claude-api-cost {__version__}")
        parser.exit()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="claude-api-cost", description=__doc__)
    ap.add_argument("--version", action=_Version, nargs=0, help="show the version and exit")
    ap.add_argument("--data-dir", help="data folder (default: the per-OS app data folder). Goes before the command: "
                    "claude-api-cost --data-dir DIR report")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create config, price history and database").set_defaults(fn=cmd_init)
    sub.add_parser("update-prices", help="check Anthropic's official pricing pages and record changes") \
        .set_defaults(fn=cmd_update_prices)
    s = sub.add_parser("scan", help="read Claude Code transcripts (exact token usage)")
    s.add_argument("--path", help="a Claude Code projects folder (default: auto-detect / config)")
    s.add_argument("--account", help="account label for these records, e.g. work or personal")
    s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("import-chat", help="estimate Claude.ai chat usage from a data export (.zip or conversations.json); sends the "
                    "text to Anthropic's token-counting endpoint with your ANTHROPIC_API_KEY, after asking")
    s.add_argument("file")
    s.add_argument("--account")
    s.add_argument("--model", help="model to assume when the export does not say")
    s.add_argument("--yes", action="store_true", help="agree to send message text to Anthropic's token-counting "
                   "endpoint without asking (needed when not run from a terminal)")
    s.set_defaults(fn=cmd_import_chat)
    s = sub.add_parser("merge-db", help="merge usage.sqlite copied from another computer")
    s.add_argument("file")
    s.set_defaults(fn=cmd_merge_db)
    for name, fn, hlp in (("report", cmd_report, "show usage and cost per billing cycle"),
                          ("run", cmd_run, "update-prices + scan + report in the terminal")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("--account", help="only this account label")
        s.add_argument("--cycles", type=_positive_int, help="number of most recent cycles (default: keep_cycles)")
        s.add_argument("--csv", help="write CSV to this file instead of printing")
        s.add_argument("--by", choices=config.GROUPINGS, default="model",
                       help="one line per model (default) or per project folder")
        s.add_argument("--path", help=argparse.SUPPRESS)
        s.set_defaults(fn=fn)
    s = sub.add_parser("prices", help="show the prices currently in effect")
    s.set_defaults(fn=cmd_prices)
    s = sub.add_parser("refresh", help="update the live HTML report (what the background job runs)")
    s.add_argument("--force", action="store_true", help="rescan and rewrite even if nothing changed")
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(fn=cmd_refresh)
    sub.add_parser("open", help="open the live report in your browser").set_defaults(fn=cmd_open)
    s = sub.add_parser("start", help="keep the report updated, show the menu bar app (macOS) or tray icon "
                                     "(Windows), connect the status line")
    s.add_argument("--no-menubar", "--no-tray", action="store_true", help="only keep the report updated")
    s.add_argument("--replace-statusline", action="store_true",
                   help="replace a different Claude Code status line you already have")
    s.set_defaults(fn=cmd_start)
    sub.add_parser("stop", help="stop the background job and the menu bar app / tray icon; remove the status line "
                                "setting") \
        .set_defaults(fn=cmd_stop)
    s = sub.add_parser("statusline", help="Claude Code status line command (reads its JSON on stdin)")
    s.set_defaults(fn=cmd_statusline)
    s = sub.add_parser("uninstall", help="remove everything: background job, data folder, program and tap/bucket")
    s.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    s.add_argument("--keep-data", action="store_true", help="keep the data folder (settings, usage, report)")
    s.add_argument("--keep-program", action="store_true", help=argparse.SUPPRESS)  # used by Scoop's uninstall hook
    s.set_defaults(fn=cmd_uninstall)
    s = sub.add_parser("update", help="install the newest release of this tool (only this tool)")
    s.add_argument("--check", action="store_true", help="only say whether there is a newer release")
    s.add_argument("--from", dest="source", metavar="FOLDER",
                   help="Windows: install the release files (zip and manifest) already in FOLDER")
    s.set_defaults(fn=cmd_update)
    sub.add_parser("check-sandbox", help="Windows: prove the tray's sandbox works on this PC") \
        .set_defaults(fn=cmd_check_sandbox)
    sub.add_parser("doctor", help="check that everything is set up and working; changes nothing") \
        .set_defaults(fn=cmd_doctor)
    s = sub.add_parser("delete-data", help="delete only the data folder, to start afresh")
    s.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    s.set_defaults(fn=cmd_delete_data)
    args = ap.parse_args(argv)
    os.umask(0o077)  # every file this tool writes is readable by you only
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (sqlite3.Error, OSError) as exc:  # expected operational failures: say what, without a traceback
        print(f"Error: {_describe(exc)}", file=sys.stderr)
        return 1
    finally:
        while _OPEN:
            _OPEN.pop().close()


if __name__ == "__main__":
    raise SystemExit(main())
