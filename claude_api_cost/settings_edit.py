"""Editing the `statusLine` entry in Claude Code's settings.json, safely.

One implementation for everything that edits that file: `start`, `stop`, `uninstall` and the
Linux and Windows launchers (which are standalone scripts that must work after this package is
gone, so the code below the marker is copied into them as text; see background.settings_code()). Only the
macOS shell wrapper has its own copy, in JavaScript (background._JXA), and a test keeps it in step.

The rules:
- Only the `statusLine` key is touched; every other setting stays as it was.
- The file keeps its permissions exactly (it can hold env values and an apiKeyHelper), is
  written through a temporary file that is never wider than 0600, and a symlink is followed, so
  a dotfile manager's link stays a link.
- A file that is not a JSON object is never edited: SettingsError says why.
- A status line the user had is saved before ours replaces it, and put back when ours is removed.
"""

# === code below is copied into the launchers (they run without this package) ===
import json, os, re, stat, sys, time

WINDOWS = sys.platform == 'win32'
_SAFE = re.compile(r'[A-Za-z0-9@%+=:,./_-]')
_ABSOLUTE = re.compile(r'(?:/|[A-Za-z]:/)')
PROGRAM = 'claude-api-cost'


class SettingsError(Exception):
    """The settings file can't be read or written safely; the message names the file."""


def split_command(command):
    """The words of a command, if it is written the way shlex.quote() writes them: bare words of
    safe characters, 'single' quotes, and "double" quotes holding nothing the shell would expand.
    None for anything else (a pipe, a variable, a backslash...): this tool never writes those."""
    words, word, started, quote = [], '', False, ''
    for ch in command:
        if quote == "'":
            if ch == "'":
                quote = ''
            else:
                word += ch
        elif quote == '"':
            if ch == '"':
                quote = ''
            elif ch in '\\$`':
                return None
            else:
                word += ch
        elif ch in '\'"':
            quote, started = ch, True
        elif ch in ' \t\n\r':
            if started:
                words.append(word)
                word, started = '', False
        elif _SAFE.fullmatch(ch):
            word, started = word + ch, True
        else:
            return None
    if quote:
        return None
    return words + [word] if started else words


def _base(path):
    return path.rsplit('/', 1)[-1]


def is_ours(status_line):
    """Is this statusLine one that claude-api-cost wrote? Exactly the forms it has written:

        claude-api-cost statusline                       (bare name, or an absolute path to it:
        /opt/homebrew/opt/claude-api-cost/bin/claude-api-cost statusline   Homebrew, ~/.local/bin)
        C:/.../python.exe -I C:/.../claude-api-cost/.../run.py statusline  (Scoop on Windows)

    Anything else is the user's, even if it mentions claude-api-cost."""
    command = status_line.get('command') if isinstance(status_line, dict) else None
    words = split_command(command) if isinstance(command, str) else None
    if not words or words[-1] != 'statusline':
        return False
    if len(words) == 2:
        return words[0] == PROGRAM or (bool(_ABSOLUTE.match(words[0])) and _base(words[0]) == PROGRAM)
    if len(words) == 4 and words[1] == '-I':
        python, run = words[0], words[2]
        return (bool(_ABSOLUTE.match(python)) and _base(python).lower() == 'python.exe'
                and bool(_ABSOLUTE.match(run)) and _base(run) == 'run.py'
                and PROGRAM in run.split('/')[:-1])
    return False


def real_path(path):
    """The file a path leads to, following symlinks. A link to nowhere is an error, not a new file."""
    real = os.path.realpath(path)
    if os.path.islink(path) and not os.path.exists(real):
        raise SettingsError('%s is a symbolic link to %s, which does not exist' % (path, real))
    return real


def load(path):
    """(real path, the settings as a dict, or None if there is no file). A BOM is accepted."""
    real = real_path(path)
    try:
        with open(real, encoding='utf-8-sig') as f:
            text = f.read()
    except FileNotFoundError:
        return real, None
    except (OSError, ValueError) as exc:
        raise SettingsError('%s could not be read (%s)' % (path, type(exc).__name__))
    if not text.strip():
        return real, {}
    try:
        data = json.loads(text)
    except ValueError:
        raise SettingsError('%s is not valid JSON, so it was left as it is' % path)
    if not isinstance(data, dict):
        raise SettingsError('%s does not hold a JSON object, so it was left as it is' % path)
    return real, data


def _replace(tmp, real):
    """os.replace, retried briefly on Windows, where a program reading the file blocks it."""
    for attempt in range(40):
        try:
            os.replace(tmp, real)
            return
        except PermissionError:
            if not WINDOWS or attempt == 39:
                raise
            time.sleep(0.05)


def write(path, data, default_mode=0o600):
    """Replace the file (the real one, behind any symlink) with `data`, keeping its permissions."""
    real = real_path(path)
    try:
        mode = stat.S_IMODE(os.stat(real).st_mode)
    except OSError:
        mode = default_mode
    tmp = os.path.join(os.path.dirname(real), '.%s.%d.tmp' % (os.path.basename(real), os.getpid()))
    try:
        os.remove(tmp)
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(real), exist_ok=True)
        # Created 0600, set to the original mode before anything is written: never wider than the
        # original at any moment, whatever umask the caller (systemd: 022) has.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            if hasattr(os, 'fchmod'):
                os.fchmod(f.fileno(), mode)
            f.write(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        _replace(tmp, real)
    except (OSError, ValueError) as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise SettingsError('%s could not be written (%s); it was left as it is' % (path, type(exc).__name__))


def _saved_status_line(saved):
    """The status line kept by connect(), or None."""
    try:
        with open(saved, encoding='utf-8-sig') as f:
            value = json.load(f).get('statusLine')
    except (OSError, ValueError, AttributeError):
        return None
    return value if value and not is_ours(value) else None


def _forget(saved):
    try:
        os.remove(saved)
    except OSError:
        pass


def connect(path, command, replace=False, saved=None):
    """Make `command` the status line. Returns 'set', 'replaced' (the user's own is kept in `saved`
    and comes back with disconnect()) or 'kept' (a different one is there and `replace` is off)."""
    real, data = load(path)
    data = data if data is not None else {}
    current = data.get('statusLine')
    result = 'set'
    if current and not is_ours(current):
        if not replace:
            return 'kept'
        if saved:
            write(saved, {'statusLine': current})  # first: if this fails, settings.json is untouched
        result = 'replaced'
    data['statusLine'] = {'type': 'command', 'command': command}
    write(path, data)
    return result


def disconnect(path, saved=None):
    """Remove our status line, putting the user's own back if connect() kept one. Returns
    'removed', 'restored' or 'none' (ours wasn't there; a kept one is then out of date: dropped)."""
    real, data = load(path)
    if data is None or not is_ours(data.get('statusLine')):
        if data is not None and saved:
            _forget(saved)
        return 'none'
    kept = _saved_status_line(saved) if saved else None
    if kept:
        data['statusLine'] = kept
    else:
        del data['statusLine']
    write(path, data)
    if saved:
        _forget(saved)
    return 'restored' if kept else 'removed'
