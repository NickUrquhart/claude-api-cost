"""Shared test set-up. The autouse fixture keeps every test away from this computer."""

from pathlib import Path

import pytest


class FakeRegistry:
    """Stands in for winreg: one shared in-memory HKEY_CURRENT_USER."""
    HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ = "HKCU", 2, 1
    store: dict = {}

    class _Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def CreateKeyEx(self, root, path, *a):
        FakeRegistry.store.setdefault(path, {})
        return self._Key(path)

    def OpenKey(self, root, path, *a):
        if path not in FakeRegistry.store:
            raise FileNotFoundError(path)
        return self._Key(path)

    def SetValueEx(self, key, name, _r, _t, value):
        FakeRegistry.store[key.path][name] = value

    def QueryValueEx(self, key, name):
        try:
            return FakeRegistry.store[key.path][name], 1
        except KeyError:
            raise FileNotFoundError(name) from None

    def DeleteValue(self, key, name):
        try:
            del FakeRegistry.store[key.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None


@pytest.fixture(autouse=True)
def _isolate_from_this_computer(tmp_path_factory, monkeypatch):
    """No test may touch the real home folder, launchd, Homebrew or Claude Code settings."""
    from claude_api_cost import background, uninstall
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.delenv("CLAUDE_API_COST_HOME", raising=False)
    monkeypatch.setattr(background, "_launchctl", lambda *a: type("R", (), {"returncode": int(a[0] == "print"),
                                                                            "stdout": "", "stderr": ""})())

    def no_real_brew(*args):
        raise AssertionError(f"a test tried to run the real `brew {' '.join(args)}`")

    monkeypatch.setattr(uninstall, "_brew", no_real_brew)

    from claude_api_cost import windows

    def no_real_system(exe, *args):
        raise AssertionError(f"a test tried to run the real `{exe} {' '.join(args)}`")

    monkeypatch.setattr(windows, "_run", no_real_system)
    monkeypatch.setattr(windows, "_registry", lambda: FakeRegistry())
    monkeypatch.setattr(windows, "_start_tray", lambda exe, ddir: (_ for _ in ()).throw(
        AssertionError("a test tried to start the real tray")))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))

    from claude_api_cost import linux

    def no_real_systemctl(*args):
        raise AssertionError(f"a test tried to run the real `systemctl --user {' '.join(args)}`")

    monkeypatch.setattr(linux, "_systemctl", no_real_systemctl)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    from claude_api_cost import updates

    def no_real_update(*a, **kw):
        raise AssertionError("a test tried to check for or install a real update")

    monkeypatch.setattr(updates, "latest_version", lambda: (_ for _ in ()).throw(updates.CheckFailed("not in tests")))
    monkeypatch.setattr(updates, "_run", no_real_update)
    monkeypatch.setattr(updates.urllib.request, "urlopen", no_real_update)
