# Checks shared by the CI steps that install and remove claude-api-cost for real on Linux.
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/claude-api-cost"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

wait_for() {  # wait_for "what" command [args...]
    what=$1; shift
    for _ in $(seq 45); do
        if "$@"; then echo "ok: $what"; return 0; fi
        sleep 2
    done
    echo "timed out waiting for $what"; return 1
}

our_status_line() {
    python3 -c 'import json, os, sys
p = os.path.expanduser("~/.claude/settings.json")
c = ((json.load(open(p)) if os.path.exists(p) else {}).get("statusLine") or {}).get("command", "")
sys.exit(0 if "claude-api-cost" in c else 1)'
}

assert_installed() {
    systemctl --user is-enabled --quiet claude-api-cost-refresh.timer || { echo "timer not enabled"; return 1; }
    systemctl --user is-active --quiet claude-api-cost-refresh.timer || { echo "timer not active"; return 1; }
    our_status_line || { echo "status line not set"; return 1; }
    test -f "$DATA/launcher.py" || { echo "no launcher"; return 1; }
    echo "installed: timer, status line, launcher, $(claude-api-cost --version)"
}

assert_removed_except_data() {
    left=""
    if test -e "$UNITS/claude-api-cost-refresh.timer"; then left="$left timer-file"; fi
    if test -e "$UNITS/claude-api-cost-refresh.service"; then left="$left service-file"; fi
    if systemctl --user is-active --quiet claude-api-cost-refresh.timer; then left="$left active-timer"; fi
    if our_status_line; then left="$left status-line"; fi
    if test -e "$HOME/.local/lib/claude-api-cost"; then left="$left program"; fi
    if test -e "$HOME/.local/bin/claude-api-cost"; then left="$left command"; fi
    if test -L "$UNITS/timers.target.wants/claude-api-cost-refresh.timer"; then left="$left timer-link"; fi
    if ls -A "$HOME/.local/lib" "$HOME/.local/bin" 2>/dev/null | grep -q '^\.claude-api-cost\.'; then left="$left lock-or-leftovers"; fi
    if [ -n "$left" ]; then echo "left behind:$left"; return 1; fi
}

assert_removed() {
    assert_removed_except_data || return 1
    if test -e "$DATA"; then echo "left behind: data folder ($(ls -A "$DATA"))"; return 1; fi
    echo "removed: timer, service, status line, program, command, data folder"
}
