#!/usr/bin/env python3
"""Reconcile only local, enabled AmneziaWG UDP listeners with UFW."""
import argparse
import fcntl
import ipaddress
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

DB = Path("/etc/x-ui/x-ui.db")
CACHE = Path("/run/3x-ui-firewall-sync/checked")
MARK = "3x-ui-pro-managed-awg"
BASE = {443}  # The main installer already permits 443/udp.
UFW = "/usr/sbin/ufw"


def desired_ports(db=DB):
    # Read-only, one consistent SQLite snapshot (including WAL).
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(inbounds)")}
        required = {"protocol", "enable", "port", "listen", "expiry_time"}
        if not required <= columns:
            raise ValueError("unsupported inbounds schema")
        local = "AND node_id IS NULL" if "node_id" in columns else ""
        rows = conn.execute(
            "SELECT port, listen FROM inbounds WHERE protocol='amneziawg' "
            "AND enable=1 AND (expiry_time=0 OR expiry_time>? ) " + local,
            (int(time.time() * 1000),),
        ).fetchall()
    ports = set()
    for port, listen in rows:
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid AWG port in database")
        if listen:
            try:
                address = ipaddress.ip_address(listen)
            except ValueError:
                raise ValueError("unsupported AWG listen address") from None
            if address.is_loopback or address.is_link_local:
                continue
        if port not in BASE:
            ports.add(port)
    return ports


def ufw(*args):
    return subprocess.run([UFW, *args], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={**os.environ, "LC_ALL": "C"}, timeout=25).stdout


def ipv6_enabled():
    raw = Path("/etc/default/ufw").read_text()
    matches = re.findall(r"^\s*IPV6\s*=\s*(yes|no)\s*(?:#.*)?$", raw, re.M)
    if len(matches) != 1:
        raise ValueError("cannot determine UFW IPv6 setting")
    return matches[0] == "yes"


# Numbered output examples: [ 1] 51820/udp ALLOW IN Anywhere # comment
# and [ 2] 51820/udp (v6) ALLOW IN Anywhere (v6) # comment.
RULE = re.compile(
    r"^\[\s*(\d+)\]\s+(\d+)/udp( \(v6\))?\s+ALLOW(?: IN)?\s+"
    r"Anywhere( \(v6\))?\s*(?:#\s*(.*?))?\s*$"
)


def read_rules():
    status = ufw("status", "numbered")
    if not re.search(r"^Status: active\s*$", status, re.M):
        raise ValueError("UFW is not active; refusing to modify rules")
    result = []
    for line in status.splitlines():
        match = RULE.fullmatch(line)
        if match and bool(match[3]) == bool(match[4]):
            result.append((int(match[1]), int(match[2]), bool(match[3]), match[5] == MARK))
        elif re.search(r"#\s*" + re.escape(MARK) + r"\s*$", line):
            raise ValueError("unrecognized managed UFW rule; refusing to modify rules")
    return result


def reconcile(ports):
    families = (False, True) if ipv6_enabled() else (False,)
    desired = {(port, v6) for port in ports for v6 in families}
    rules = read_rules()
    # Explicit source family prevents ufw from updating an existing rule in
    # the other address family (which might belong to the administrator).
    for port, v6 in sorted(desired):
        if any((p, f) == (port, v6) for _, p, f, _ in rules):
            continue
        source = "::/0" if v6 else "0.0.0.0/0"
        ufw("allow", "in", "proto", "udp", "from", source, "to", "any",
            "port", str(port), "comment", MARK)
        rules = read_rules()
        if not any((p, f) == (port, v6) for _, p, f, _ in rules):
            raise ValueError("new UFW rule could not be verified")
        print(f"Allowed AWG {port}/udp IPv{6 if v6 else 4}")
    # Re-read numbering before each deletion. Never delete unmarked rules,
    # even when they use the same port (including the permanent 443 rule).
    while True:
        rules = read_rules()
        stale = [r for r in rules if r[3] and (r[1], r[2]) not in desired]
        if not stale:
            return
        number, port, v6, _ = max(stale)
        ufw("--force", "delete", str(number))
        after = read_rules()
        if sum(r[3] and r[1:3] == (port, v6) for r in after) >= sum(
            r[3] and r[1:3] == (port, v6) for r in rules
        ):
            raise ValueError("managed UFW deletion could not be verified")
        print(f"Removed AWG {port}/udp IPv{6 if v6 else 4}")


def synchronize(force=False, remove=False):
    ports = set() if remove else desired_ports()
    signature = ",".join(map(str, sorted(ports)))
    if not force and not remove:
        try:
            stamp, previous = CACHE.read_text().splitlines()
            if previous == signature and 0 <= time.monotonic() - float(stamp) < 290:
                return
        except (OSError, ValueError):
            pass
    reconcile(ports)
    if not remove:
        CACHE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(f"{time.monotonic()}\n{signature}\n")
        tmp.replace(CACHE)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    try:
        CACHE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (CACHE.parent / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            synchronize(force=args.force, remove=args.remove)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"AWG firewall sync: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
