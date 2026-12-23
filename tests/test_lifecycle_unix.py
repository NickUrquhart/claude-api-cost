"""The install / update / stop / uninstall lifecycle on Linux and macOS: an update that is killed
half way, jobs that outlive their Python, `delete-data` with a job running, stopping jobs that are
mid-refresh, and cron. Each test fails without the fix it is named for."""
import importlib.util
import json
import os
import re
import subprocess
import shutil
import sys
from pathlib import Path, PurePosixPath

import pytest

from claude_api_cost import background, cli, config, linux, uninstall, updates

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths and shell scripts")
on_linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
ROOT = Path(__file__).resolve().parents[1]


def _installer():
    spec = importlib.util.spec_from_file_location("installer", ROOT / "packaging" / "linux" / "install.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install(python="/usr/bin/python3"):
    program = Path.home() / ".local" / "lib" / "claude-api-cost"
    program.mkdir(parents=True)
    (program / "run.py").write_text("x")
    command = Path.home() / ".local" / "bin" / "claude-api-cost"
    rec = {"installer": linux.INSTALLER, "version": "0.8.0", "source": "/srv/x.git", "python": python,
           "command": str(command)}
    (program / "install.json").write_text(json.dumps(rec))
    command.parent.mkdir(parents=True)
    command.write_text(f"#!/bin/sh\n{linux.COMMAND_TAG}\nexec x\n")
    return linux.read_record(program)


def _launcher(install, ddir, grace=0):
    ns = {"__name__": "launcher"}
    exec(linux.launcher_source(install, ddir, grace=grace), ns)
    calls = []
    ns["systemctl"] = lambda *args: calls.append(args)
    return ns, calls


def _fake_systemctl(monkeypatch, fail=()):
    calls = []

    def run(*args):
        calls.append(args)
        bad = args[0] in fail
        return subprocess.CompletedProcess(args, 1 if bad else 0, "", "Failed to connect to bus" if bad else "")

    monkeypatch.setattr(linux, "_systemctl", run)
    return calls


# ------------------------------------------------------------------ 1. an update killed half way

@posix
def test_swap_puts_the_old_program_back_when_it_fails(tmp_path):
    installer = _installer()
    program, stage, old = tmp_path / "prog", tmp_path / "stage", tmp_path / "old"
    program.mkdir()
    (program / "run.py").write_text("old")
    with pytest.raises(FileNotFoundError):  # the new copy has vanished
        installer.swap(stage, program, old)
    assert (program / "run.py").read_text() == "old" and not old.exists()

    class Interrupted:  # Ctrl-C or SIGTERM arrives between the two renames
        def rename(self, _target):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        installer.swap(Interrupted(), program, old)
    assert (program / "run.py").read_text() == "old" and not old.exists()


def _two_programs(tmp_path):
    program, stage, old = tmp_path / "prog", tmp_path / "stage", tmp_path / "old"
    for folder, text in ((program, "old"), (stage, "new")):
        folder.mkdir()
        (folder / "run.py").write_text(text)
        (folder / "install.json").write_text("{}")
    return program, stage, old


@posix
def test_swap_removes_the_old_copy_only_once_the_new_program_is_in_place(tmp_path):
    installer = _installer()
    program, stage, old = _two_programs(tmp_path)
    installer.swap(stage, program, old)
    assert (program / "run.py").read_text() == "new" and not old.exists() and not stage.exists()


@posix
def test_swap_keeps_the_only_copy_when_it_cannot_put_it_back(tmp_path, monkeypatch):
    """Both renames fail: the old program must survive, and say where it is."""
    installer = _installer()
    program, stage, old = _two_programs(tmp_path)
    real = Path.rename

    def rename(self, target):
        if self in (stage, old):   # the new copy can't go in, and the old one can't come back
            raise PermissionError("denied")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(installer.SwapFailed) as caught:
        installer.swap(stage, program, old)
    assert str(old) in str(caught.value) and caught.value.kept == old
    assert (old / "run.py").read_text() == "old" and not program.exists()


@posix
def test_install_keeps_the_old_program_when_the_swap_fails_both_ways_and_the_next_run_restores_it(tmp_path, monkeypatch):
    installer = _installer()
    monkeypatch.setattr(installer, "commit", lambda: None)
    monkeypatch.setattr(installer, "runs", lambda *a: None)
    program = Path.home() / ".local" / "lib" / "claude-api-cost"
    command = Path.home() / ".local" / "bin" / "claude-api-cost"
    program.mkdir(parents=True)
    (program / "run.py").write_text("old")
    (program / "install.json").write_text("{}")
    real = Path.rename

    def rename(self, target):
        if self.name.endswith((".new", ".old")):
            raise PermissionError("denied")
        return real(self, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", rename)
        assert installer.install_program(program, command, "9.9.9", sys.executable, None) == 1
    kept = [p for p in program.parent.iterdir() if p.name.endswith(".old")]
    assert len(kept) == 1 and (kept[0] / "run.py").read_text() == "old" and not program.exists()
    assert not [p for p in program.parent.iterdir() if p.name.endswith(".new")]   # the staging copy is cleaned
    assert linux.restore_old(program) and (program / "run.py").read_text() == "old"   # what the next run does


@posix
def test_a_new_program_that_does_not_run_never_replaces_the_old_one(tmp_path, monkeypatch):
    installer = _installer()
    monkeypatch.setattr(installer, "commit", lambda: None)
    program = Path.home() / ".local" / "lib" / "claude-api-cost"
    command = Path.home() / ".local" / "bin" / "claude-api-cost"
    program.mkdir(parents=True)
    (program / "run.py").write_text("old")
    monkeypatch.setattr(installer, "runs", lambda *a: "ImportError: broken")
    assert installer.install_program(program, command, "9.9.9", sys.executable, None) == 1
    assert (program / "run.py").read_text() == "old" and not command.exists()
    assert [p.name for p in program.parent.iterdir()] == ["claude-api-cost"]  # no staging left


@posix
def test_runs_checks_the_staged_program_says_its_version(tmp_path):
    installer = _installer()
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "run.py").write_text("print('claude-api-cost 1.2.3')\n")
    assert installer.runs(stage, sys.executable, "1.2.3") is None
    assert installer.runs(stage, sys.executable, "1.2.4")           # wrong version
    (stage / "run.py").write_text("raise SystemExit('boom')\n")
    assert "boom" in installer.runs(stage, sys.executable, "1.2.3")  # does not start
    assert installer.runs(stage, str(tmp_path / "no-python"), "1.2.3")  # no such Python


@posix
def test_installer_restores_an_old_program_left_aside_and_cleans_leftovers(tmp_path):
    install = _install()
    program, command = Path(install["program"]), Path(install["command"])
    aside = program.parent / ".claude-api-cost.4242.old"
    program.rename(aside)            # killed between the two renames
    (program.parent / ".claude-api-cost.4243.new").mkdir()
    (command.parent / ".claude-api-cost.4244.tmp").write_text("x")
    (program.parent / ".claude-api-cost.notes").write_text("not ours")   # not a pid: not ours to remove
    assert linux.restore_old(program) and (program / "install.json").is_file()
    linux.clean_leftovers(program, command)
    assert sorted(p.name for p in program.parent.iterdir()) == [".claude-api-cost.notes", "claude-api-cost"]
    assert [p.name for p in command.parent.iterdir()] == ["claude-api-cost"]


@posix
def test_launcher_puts_back_a_program_left_aside_instead_of_cleaning_up(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    install = _install()
    program = Path(install["program"])
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text("{}")
    (ddir / "program-missing-since").write_text("1")                  # missing "for ever"
    ns, calls = _launcher(install, ddir, grace=0)
    program.rename(program.parent / ".claude-api-cost.4242.old")
    ran = tmp_path / "ran"
    (program.parent / ".claude-api-cost.4242.old" / "run.py").write_text(f"open({str(ran)!r}, 'w').write('x')\n")
    ns["main"]()
    assert ran.exists() and (ddir / "config.json").exists() and calls == []
    assert (program / "install.json").is_file()


def _kept_old(program: Path) -> Path:
    """The program set aside by an update whose swap failed both ways: only this copy is left."""
    old = program.parent / ".claude-api-cost.4242.old"
    program.rename(old)
    return old


@posix
def test_leftover_cleaning_keeps_an_old_copy_while_no_program_is_in_place(tmp_path):
    install = _install()
    program, command = Path(install["program"]), Path(install["command"])
    old = _kept_old(program)
    (program.parent / ".claude-api-cost.4243.new").mkdir()
    (command.parent / ".claude-api-cost.4244.tmp").write_text("x")
    linux.clean_leftovers(program, command)          # as after restore_old couldn't move it
    assert sorted(p.name for p in program.parent.iterdir()) == [old.name]
    assert (old / "run.py").is_file() and [p.name for p in command.parent.iterdir()] == ["claude-api-cost"]
    program.mkdir()                                  # once a program is in place, the old copy is a leftover
    (program / "run.py").write_text("")
    linux.clean_leftovers(program, command)
    assert sorted(p.name for p in program.parent.iterdir()) == ["claude-api-cost"]


@posix
def test_launcher_never_self_cleans_while_an_old_copy_waits_to_be_put_back(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    install = _install()
    program = Path(install["program"])
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text("{}")
    (ddir / "program-missing-since").write_text("1")                  # missing "for ever"
    ns, calls = _launcher(install, ddir, grace=0)
    old = _kept_old(program)
    real = os.rename
    monkeypatch.setattr(os, "rename", lambda a, b: (_ for _ in ()).throw(PermissionError("denied"))
                        if str(a) == str(old) else real(a, b))
    ns["main"]()                                                      # can't put it back this time
    assert calls == [] and (ddir / "config.json").exists() and (old / "run.py").is_file()
    assert Path(install["command"]).exists()
    monkeypatch.setattr(os, "rename", real)
    ran = tmp_path / "ran"
    (old / "run.py").write_text(f"open({str(ran)!r}, 'w').write('x')\n")
    ns["main"]()                                                      # the next run puts it back and runs
    assert ran.exists() and (program / "install.json").is_file()


@posix
def test_installer_keeps_its_lock_file_while_an_old_copy_is_kept(tmp_path, monkeypatch):
    installer = _installer()
    install = _install()
    program = Path(install["program"])
    record = json.loads((program / "install.json").read_text())
    (program / "install.json").write_text(json.dumps({**record, "installer": installer.INSTALLER}))
    monkeypatch.setattr(installer.signal, "signal", lambda *a: None)   # not this test process's handlers
    lock = linux.lock_path(program)

    def swap_failed_both_ways(program, *a):
        _kept_old(program)
        return 1
    monkeypatch.setattr(installer, "install_program", swap_failed_both_ways)
    assert installer.main(["--any-os", "--source", "https://github.com/x/y.git"]) == 1
    assert lock.exists() and linux.kept_olds(program)                   # something is left: so is the lock file

    def first_install_failed(program, *a):
        return 1
    for old in linux.kept_olds(program):
        shutil.rmtree(old)
    monkeypatch.setattr(installer, "install_program", first_install_failed)
    assert installer.main(["--any-os", "--source", "https://github.com/x/y.git"]) == 1
    assert not lock.exists()                                           # nothing at all left: not even the lock


@posix
def test_launcher_does_not_clean_up_while_an_install_holds_the_lock(tmp_path, monkeypatch):
    import shutil
    monkeypatch.chdir(tmp_path)
    install = _install()
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text("{}")
    (ddir / "program-missing-since").write_text("1")
    shutil.rmtree(install["program"])                                # between the renames: no run.py
    ns, calls = _launcher(install, ddir, grace=0)
    fd = linux.acquire_lock(linux.lock_path(Path(install["program"])))
    try:
        ns["main"]()
        assert (ddir / "config.json").exists() and calls == [] and Path(install["command"]).exists()
    finally:
        linux.release_lock(fd)
    ns["main"]()                                                      # the lock is free: truly missing
    assert not ddir.exists()


@posix
def test_launcher_clean_up_removes_leftovers_and_the_lock(tmp_path, monkeypatch):
    import shutil
    monkeypatch.chdir(tmp_path)
    install = _install()
    program, command = Path(install["program"]), Path(install["command"])
    shutil.rmtree(program)
    (program.parent / ".claude-api-cost.1.new").mkdir()
    (program.parent / ".claude-api-cost.2.old").mkdir()              # no install.json: not a program to restore
    (command.parent / ".claude-api-cost.3.tmp").write_text("x")
    ddir = tmp_path / "data"
    ns, _calls = _launcher(install, ddir, grace=0)
    ns["main"]()
    assert [p.name for p in program.parent.iterdir()] == [] and [p.name for p in command.parent.iterdir()] == []


@posix
def test_installs_are_serialised_and_uninstall_removes_the_lock(tmp_path):
    install = _install()
    program = Path(install["program"])
    lock = linux.lock_path(program)
    fd = linux.acquire_lock(lock)
    with pytest.raises(linux.InstallBusy):
        linux.acquire_lock(lock, wait=0)
    with pytest.raises(ValueError, match="running"):
        linux.remove_program(install)                                # not while an update is running
    assert program.exists()
    linux.release_lock(fd)
    linux.remove_program(install)
    assert not program.exists() and not lock.exists() and not Path(install["command"]).exists()


@posix
def test_a_lock_file_deleted_by_its_holder_is_not_a_lock(tmp_path):
    lock = tmp_path / ".claude-api-cost.lock"
    first = linux.acquire_lock(lock)
    lock.unlink()                                                    # uninstall removes it while held
    second = linux.acquire_lock(lock)                                # a new file: a new lock
    assert os.fstat(second).st_ino == os.stat(lock).st_ino
    linux.release_lock(first)
    linux.release_lock(second)


# ------------------------------------------------------------------ 2. the job's time limit

def test_service_time_limit_is_well_above_an_update():
    text = linux.service_text("/usr/bin/python3", Path("/x/launcher.py"))
    seconds = {"h": 3600, "min": 60}
    value, unit = re.fullmatch(r"(\d+)(h|min)", re.search(r"TimeoutStartSec=(\S+)", text)[1]).groups()
    # a clone, then the installer: each may take INSTALL_TIMEOUT; the refresh around them takes a while too
    assert int(value) * seconds[unit] >= 2 * updates.INSTALL_TIMEOUT + 600


# ------------------------------------------------------------------ 3. delete-data with a job set up

def _data_folder(tmp_path):
    ddir = tmp_path / "data"
    ddir.mkdir()
    for name in ("config.json", "usage.sqlite", "launcher.py"):
        (ddir / name).write_text("x")
    return ddir


def test_delete_data_stops_the_job_first_and_says_so(tmp_path, monkeypatch, capsys):
    ddir = _data_folder(tmp_path)
    events = []
    monkeypatch.setattr(cli, "_background_set_up", lambda d: True)
    monkeypatch.setattr(cli, "_stop_background", lambda d: events.append(("stop", d.exists())) or ["Job stopped."])
    questions = []
    monkeypatch.setattr(cli, "_confirm", lambda q: questions.append(q) or True)
    assert cli.main(["--data-dir", str(ddir), "delete-data"]) == 0
    assert events == [("stop", True)] and not ddir.exists()          # stopped while the folder still existed
    assert "stopped first" in questions[0]
    out = capsys.readouterr().out
    assert "Job stopped." in out and "claude-api-cost start" in out


def test_delete_data_deletes_nothing_if_the_job_cannot_be_stopped(tmp_path, monkeypatch, capsys):
    ddir = _data_folder(tmp_path)
    monkeypatch.setattr(cli, "_background_set_up", lambda d: True)

    def refuse(d):
        raise RuntimeError("launchctl bootout failed")

    monkeypatch.setattr(cli, "_stop_background", refuse)
    assert cli.main(["--data-dir", str(ddir), "delete-data", "--yes"]) == 1
    assert ddir.exists() and "Error: launchctl bootout failed" in capsys.readouterr().err


def test_delete_data_with_no_job_just_deletes(tmp_path, monkeypatch):
    ddir = _data_folder(tmp_path)
    monkeypatch.setattr(cli, "_background_set_up", lambda d: False)
    monkeypatch.setattr(cli, "_stop_background", lambda d: pytest.fail("nothing to stop"))
    assert cli.main(["--data-dir", str(ddir), "delete-data", "--yes"]) == 0 and not ddir.exists()


@on_linux
def test_delete_data_on_linux_removes_the_timer_and_status_line_before_the_folder(tmp_path, monkeypatch, capsys):
    install = _install(sys.executable)
    monkeypatch.setattr(linux, "linux_install", lambda *a: install)
    calls = _fake_systemctl(monkeypatch)
    assert cli.main(["--data-dir", str(config.data_dir()), "start"]) == 0
    assert background.statusline_is_ours() and linux.is_running()
    assert cli.main(["--data-dir", str(config.data_dir()), "delete-data", "--yes"]) == 0
    assert not config.data_dir().exists() and not linux.is_running() and not background.statusline_is_ours()
    assert ("disable", "--now", linux.TIMER) in calls


# ------------------------------------------------------------------ 4. the recorded Python is gone

def _fake_python3_dir(tmp_path):
    """A PATH folder whose python3 is this interpreter (so the 3.10 check really runs)."""
    bin_dir = tmp_path / "pathbin"
    bin_dir.mkdir()
    fake = bin_dir / "python3"
    fake.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    fake.chmod(0o755)
    return bin_dir


@posix
def test_the_command_falls_back_to_python3_when_its_python_is_gone(tmp_path):
    installer = _installer()
    run = tmp_path / "run.py"
    run.write_text("import sys\nprint('ran', *sys.argv[1:])\n")
    command = tmp_path / "claude-api-cost"
    command.write_text(installer.wrapper(str(tmp_path / "gone" / "python3"), run))
    command.chmod(0o755)
    env = {"PATH": f"{_fake_python3_dir(tmp_path)}:/usr/bin:/bin"}
    r = subprocess.run([str(command), "--version"], env=env, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "ran --version", r.stderr
    r = subprocess.run([str(command), "x"], env={"PATH": "/nonexistent"}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 127 and "installer again" in r.stderr and linux.COMMAND_TAG in command.read_text()


@posix
def test_the_unit_falls_back_to_python3_when_its_python_is_gone(tmp_path):
    launcher = tmp_path / "launcher.py"
    launcher.write_text("print('launcher ran')\n")
    env = {"PATH": f"{_fake_python3_dir(tmp_path)}:/usr/bin:/bin"}
    for python in (str(tmp_path / "gone"), sys.executable):
        r = subprocess.run(["/bin/sh", "-c", linux._PICK_PYTHON, "sh", python, str(launcher)], env=env,
                           capture_output=True, text=True, timeout=60)
        assert r.stdout.strip() == "launcher ran", r.stderr
    text = linux.service_text(str(tmp_path / "gone"), launcher)
    assert "ExecStart=/bin/sh -c " in text and "$$1" in text and "%%" not in text.replace("%%h", "")


@posix
def test_start_warns_when_the_recorded_python_is_gone(tmp_path, monkeypatch):
    install = _install(str(tmp_path / "gone" / "python3"))
    _fake_systemctl(monkeypatch)
    notes = linux.start(install, tmp_path / "data")
    assert any("is gone" in n and "installer again" in n for n in notes)
    assert "sh " + str(tmp_path / "gone" / "python3") in (linux.units_dir() / linux.SERVICE).read_text()
    monkeypatch.setattr(linux.shutil, "which", lambda name: None)         # and no python3 either
    with pytest.raises(ValueError, match="no python3"):
        linux.start(install, tmp_path / "data")


# ------------------------------------------------------------------ 5. stop waits for a refresh in flight

@posix
def test_stop_also_stops_the_service_and_waits_for_it(tmp_path, monkeypatch):
    _install()
    calls = _fake_systemctl(monkeypatch)
    linux.start(linux.read_record(Path.home() / ".local" / "lib" / "claude-api-cost"), tmp_path / "data")
    calls.clear()
    linux.stop()
    assert calls[:2] == [("disable", "--now", linux.TIMER), ("stop", linux.SERVICE)]   # `stop` returns once it ended


@pytest.mark.skipif(sys.platform == "win32", reason="background.py is the macOS module (os.getuid)")
def test_macos_remove_waits_until_the_job_is_unloaded(tmp_path, monkeypatch):
    events = []
    state = {"prints": 0}
    plist = background.plist_path(background.REFRESH_LABEL)
    plist.parent.mkdir(parents=True)
    plist.write_text("x")

    def launchctl(*args):
        events.append(args[0])
        if args[0] == "print":
            state["prints"] += 1
            assert plist.exists()              # the job's file stays until it has stopped
            return subprocess.CompletedProcess(args, 0 if state["prints"] < 4 else 1, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(background, "_launchctl", launchctl)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert background._remove(background.REFRESH_LABEL) is True
    assert events == ["bootout", "print", "print", "print", "print"] and not plist.exists()


# ------------------------------------------------------------------ 6. systemctl cannot disable

@posix
def test_stop_removes_the_timer_link_itself_when_systemctl_cannot(tmp_path, monkeypatch):
    install = _install()
    _fake_systemctl(monkeypatch)
    linux.start(install, tmp_path / "data")
    link = linux.wants_link()
    link.parent.mkdir(parents=True)
    link.symlink_to(linux.units_dir() / linux.TIMER)                 # what `enable` makes
    _fake_systemctl(monkeypatch, fail=("disable", "stop", "daemon-reload", "reset-failed"))
    notes = linux.stop()
    assert not os.path.lexists(link) and not any(p.exists() for p in linux.unit_paths())
    assert any("could not be asked" in n and "Failed to connect to bus" in n for n in notes)
    assert not linux.is_running()


@posix
def test_launcher_clean_up_removes_the_timer_link(tmp_path, monkeypatch):
    import shutil
    monkeypatch.chdir(tmp_path)
    install = _install()
    shutil.rmtree(install["program"])
    link = linux.wants_link()
    link.parent.mkdir(parents=True)
    link.symlink_to(linux.units_dir() / linux.TIMER)
    ns, _calls = _launcher(install, tmp_path / "data", grace=0)      # systemctl stubbed: as if it failed
    ns["main"]()
    assert not os.path.lexists(link)


# ------------------------------------------------------------------ 7. cron

@posix
def test_cron_line_is_guarded_and_start_says_how_to_remove_it(tmp_path, monkeypatch):
    install = _install()
    monkeypatch.setattr(linux, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 1, "", "no bus"))
    notes = linux.start(install, tmp_path / "data")
    line = linux.cron_line(Path(install["command"]), tmp_path / "data")
    assert f"--data-dir {tmp_path / 'data'} refresh" in line
    assert "--data-dir" not in linux.cron_line(Path(install["command"]), Path.home() / ".local/share/claude-api-cost")
    assert line in notes[-1] and "[ -x " in line and "remove it" in notes[-1]
    job = line.removeprefix("* * * * * ")
    command = Path(install["command"])
    command.write_text("#!/bin/sh\necho ran\n")
    command.chmod(0o755)
    run = lambda: subprocess.run(["/bin/sh", "-c", job], capture_output=True, text=True, timeout=30)
    assert run().stdout == "ran\n"
    command.unlink()                                                  # uninstalled: cron does nothing, says nothing
    r = run()
    assert (r.returncode, r.stdout, r.stderr) == (1, "", "") or (r.stdout, r.stderr) == ("", "")
    assert linux.cron_line(Path("/h/50%/x")).count("\\%") == 2          # % ends a crontab command


@posix
def test_stop_tells_you_to_remove_a_cron_line_and_never_edits_the_crontab(tmp_path, monkeypatch):
    install = _install()
    cron = f"MAILTO=me\n{linux.cron_line(Path(install['command']))}\n# {install['command']} refresh (comment)\n"
    monkeypatch.setattr(linux, "_crontab_list", lambda: cron)
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a) or pytest.fail("no process"))
    notes = linux.cron_advice(Path(install["command"]))
    assert len(notes) == 1 and "crontab -e" in notes[0] and "[ -x" in notes[0] and "comment" not in notes[0]
    assert linux.stop(command=Path(install["command"]))[-1] == notes[0] and ran == []
    monkeypatch.setattr(linux, "_crontab_list", lambda: "0 * * * * other-job\n")
    assert linux.stop() == ["Nothing was running."]


@posix
def test_uninstall_prints_the_cron_advice(tmp_path, monkeypatch, capsys):
    install = _install(sys.executable)
    monkeypatch.setattr(linux, "linux_install", lambda *a: install)
    monkeypatch.setattr(linux, "_crontab_list", lambda: linux.cron_line(Path(install["command"])) + "\n")
    monkeypatch.setattr(sys, "platform", "linux")
    assert cli.main(["--data-dir", str(tmp_path / "data"), "uninstall", "--yes"]) == 0
    assert "crontab -e" in capsys.readouterr().out and not Path(install["program"]).exists()


# ------------------------------------------------------------------ 8. $ in ExecStart

def test_dollar_signs_in_paths_are_escaped_for_systemd():
    text = linux.service_text("/usr/bin/python3", PurePosixPath("/home/a$b/${HOME}/launcher.py"))
    line = next(l for l in text.splitlines() if l.startswith("ExecStart="))
    assert '"/home/a$$b/$${HOME}/launcher.py"' in line
    assert not re.search(r"(?<!\$)\$(?!\$)", line.replace("$$", ""))   # every $ is doubled, the script's too


# ------------------------------------------------------------------ 9. clean one-line errors

@on_linux
def test_start_failure_is_one_line_and_leaves_nothing_set_up(tmp_path, monkeypatch, capsys):
    install = _install(sys.executable)
    monkeypatch.setattr(linux, "linux_install", lambda *a: install)
    _fake_systemctl(monkeypatch, fail=("enable",))
    ddir = tmp_path / "data"
    assert cli.main(["--data-dir", str(ddir), "start"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: systemctl --user enable --now") and "Traceback" not in err and err.count("\n") == 1
    assert not any(p.exists() for p in linux.unit_paths()) and not (ddir / "launcher.py").exists()


def test_start_and_stop_report_system_errors_on_one_line(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("launchctl", 60)

    monkeypatch.setattr(cli, "_start", boom)
    monkeypatch.setattr(cli, "_stop_background", boom)
    for cmd in ("start", "stop"):
        assert cli.main(["--data-dir", str(tmp_path / "d"), cmd]) == 1
    err = capsys.readouterr().err
    assert err.count("Error:") == 2 and "Traceback" not in err
