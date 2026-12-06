import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("sync", Path(__file__).resolve().parents[1] / "assets/firewall-sync/firewall-sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class FakeUFW:
    def __init__(self, rules=(), active=True):
        self.rules = list(rules)
        self.active = active
        self.changes = []

    def __call__(self, *args):
        if args == ("status", "numbered"):
            if not self.active:
                return "Status: inactive\n"
            lines = ["Status: active", "", "     To                         Action      From"]
            for n, (port, v6, comment) in enumerate(self.rules, 1):
                family = " (v6)" if v6 else ""
                lines.append(f"[{n:2d}] {port}/udp{family}   ALLOW IN    Anywhere{family}" + (f" # {comment}" if comment else ""))
            return "\n".join(lines)
        self.changes.append(args)
        if args[0] == "allow":
            self.rules.append((int(args[9]), args[5] == "::/0", args[-1]))
        elif args[:2] == ("--force", "delete"):
            del self.rules[int(args[2])-1]
        else:
            raise AssertionError(args)
        return ""


class SyncTests(unittest.TestCase):
    def test_db_filter_and_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            c = sqlite3.connect(db)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE inbounds (protocol TEXT, enable INT, port INT, listen TEXT, expiry_time INT, node_id INT)")
            c.executemany("INSERT INTO inbounds VALUES (?,?,?,?,?,?)", [
                ("amneziawg", 1, 51820, "", 0, None),
                ("amneziawg", 1, 51820, "::", 0, None),
                ("amneziawg", 1, 443, "", 0, None),
                ("amneziawg", 1, 51821, "", 0, 7),
                ("amneziawg", 0, 51822, "", 0, None),
                ("vless", 1, 51823, "", 0, None),
                ("amneziawg", 1, 51824, "127.0.0.1", 0, None),
                ("amneziawg", 1, 51825, "", 1, None),
            ])
            c.commit()
            self.assertEqual(sync.desired_ports(db), {51820})
            c.execute("INSERT INTO inbounds VALUES ('amneziawg',1,65536,'',0,NULL)")
            c.commit()
            with self.assertRaises(ValueError):
                sync.desired_ports(db)
            c.close()
            with self.assertRaises(sqlite3.Error):
                sync.desired_ports(Path(temp) / "missing")

    def test_create_manual_change_remove_and_idempotency(self):
        f = FakeUFW([(443, False, ""), (51820, False, "admin")])
        with patch.object(sync, "ufw", f), patch.object(sync, "ipv6_enabled", return_value=True):
            sync.reconcile({51820})
            self.assertIn((51820, True, sync.MARK), f.rules)
            self.assertIn((51820, False, "admin"), f.rules)
            before = len(f.changes)
            sync.reconcile({51820})
            self.assertEqual(len(f.changes), before)
            sync.reconcile({51821})
            self.assertNotIn((51820, True, sync.MARK), f.rules)
            self.assertIn((51821, False, sync.MARK), f.rules)
            self.assertIn((51821, True, sync.MARK), f.rules)
            sync.reconcile(set())
            self.assertEqual(f.rules, [(443, False, ""), (51820, False, "admin")])

    def test_ipv4_only_and_numbered_allow_format(self):
        f = FakeUFW()
        with patch.object(sync, "ufw", f), patch.object(sync, "ipv6_enabled", return_value=False):
            sync.reconcile({51820})
            self.assertEqual(f.rules, [(51820, False, sync.MARK)])
        with patch.object(sync, "ufw", return_value="Status: active\n[ 1] 51820/udp ALLOW Anywhere # " + sync.MARK):
            self.assertEqual(sync.read_rules(), [(1, 51820, False, True)])

    def test_inactive_and_invalid_rule_not_modified(self):
        f = FakeUFW(active=False)
        with patch.object(sync, "ufw", f), patch.object(sync, "ipv6_enabled", return_value=False):
            with self.assertRaises(ValueError):
                sync.reconcile({51820})
            self.assertEqual(f.changes, [])
        with patch.object(sync, "ufw", return_value="Status: active\n[ 1] 123/tcp ALLOW IN Anywhere # " + sync.MARK):
            with self.assertRaises(ValueError):
                sync.read_rules()

    def test_db_failure_keeps_rules_and_cache_skips_unchanged(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(sync, "CACHE", Path(temp) / "checked"), patch.object(sync, "reconcile") as rec:
            with patch.object(sync, "desired_ports", side_effect=sqlite3.DatabaseError):
                with self.assertRaises(sqlite3.DatabaseError):
                    sync.synchronize()
                rec.assert_not_called()
            with patch.object(sync, "desired_ports", return_value={51820}):
                sync.synchronize()
                sync.synchronize()
                self.assertEqual(rec.call_count, 1)
                sync.synchronize(force=True)
                self.assertEqual(rec.call_count, 2)
            with patch.object(sync, "desired_ports", return_value=set()):
                sync.synchronize()
                rec.assert_called_with(set())


if __name__ == "__main__":
    unittest.main()
