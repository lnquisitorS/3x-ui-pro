#!/bin/bash
# Install/uninstall only the AWG firewall synchronizer; never reinstall 3x-ui.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root." >&2; exit 1; }
base="https://raw.githubusercontent.com/lnquisitorS/3x-ui-pro/agent/restore-auto-domain/assets/firewall-sync"
name=3x-ui-firewall-sync
target=/usr/local/lib/3x-ui-pro/firewall-sync.py
units=/etc/systemd/system

stop_sync() {
    systemctl disable --now "$name.path" "$name.timer" 2>/dev/null || true
    systemctl stop "$name.service" "$name-recheck.service" 2>/dev/null || true
}

case "${1:---install}" in
    --install)
        [[ -f /etc/x-ui/x-ui.db ]] || { echo "3x-ui database not found." >&2; exit 1; }
        for cmd in python3 curl ufw systemctl; do
            command -v "$cmd" >/dev/null || { echo "Missing: $cmd" >&2; exit 1; }
        done
        tmp=$(mktemp -d)
        trap 'rm -rf "$tmp"' EXIT
        for f in firewall-sync.py "$name.service" "$name.path" "$name.timer" "$name-recheck.service"; do
            curl -fsSL --retry 3 "$base/$f" -o "$tmp/$f"
        done
        python3 -m py_compile "$tmp/firewall-sync.py"
        stop_sync
        install -D -m 0755 "$tmp/firewall-sync.py" "$target"
        for ext in service path timer; do
            install -m 0644 "$tmp/$name.$ext" "$units/$name.$ext"
        done
        install -m 0644 "$tmp/$name-recheck.service" "$units/$name-recheck.service"
        systemctl daemon-reload
        systemctl enable --now "$name.path" "$name.timer"
        systemctl start "$name-recheck.service"
        ;;
    --uninstall)
        stop_sync
        if [[ -f "$target" ]]; then
            # On error keep the program and units for an explicit retry.
            python3 "$target" --remove
        fi
        rm -f "$target" "$units/$name.service" "$units/$name.path" "$units/$name.timer" "$units/$name-recheck.service"
        rm -rf /run/3x-ui-firewall-sync
        systemctl daemon-reload
        ;;
    *) echo "Usage: $0 [--install|--uninstall]" >&2; exit 2 ;;
esac
