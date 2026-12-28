"""Unit tests for MAC address ARP utilities, DB migration, and IP-sync reconciliation."""

import os
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from yutovnc.arp_utils import (
    get_arp_table,
    is_valid_unicast_mac,
    normalize_mac_address,
    parse_arp_output,
)
from yutovnc.database import Database
from yutovnc.models import Host
from yutovnc.scanner import ScanResult, reconcile_scan_with_arp, suggest_scan_subnet
from yutovnc.security import encrypt_password_dpapi
from yutovnc.ui.main_window import MainWindow


class TestArpAndSyncIp(unittest.TestCase):
    def setUp(self):
        fd, self.temp_db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)

    def tearDown(self):
        import gc
        import time

        gc.collect()
        for _ in range(5):
            try:
                for p in (self.temp_db_path, self.temp_db_path + "-wal", self.temp_db_path + "-shm"):
                    if os.path.exists(p):
                        os.remove(p)
                break
            except PermissionError:
                time.sleep(0.05)

    def test_mac_normalization_and_validation(self):
        self.assertEqual(normalize_mac_address("aa-bb-cc-dd-ee-ff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(normalize_mac_address("00:1a:2b:3c:4d:5e"), "00:1A:2B:3C:4D:5E")
        self.assertEqual(normalize_mac_address("001a.2b3c.4d5e"), "00:1A:2B:3C:4D:5E")
        self.assertEqual(normalize_mac_address("invalid"), "")

        self.assertTrue(is_valid_unicast_mac("00:1A:2B:3C:4D:5E"))
        self.assertFalse(is_valid_unicast_mac("ff-ff-ff-ff-ff-ff"))
        self.assertFalse(is_valid_unicast_mac("01-00-5e-00-00-16"))
        self.assertFalse(is_valid_unicast_mac("00-00-00-00-00-00"))

    def test_parse_arp_output_filters_invalid_entries(self):
        sample = """
Interface: 10.40.104.5 --- 0x6
  Internet Address      Physical Address      Type
  10.40.104.1           00-11-22-33-44-55     dynamic
  10.40.104.12          aa-bb-cc-dd-ee-01     dynamic
  10.40.104.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
  127.0.0.1             00-00-00-00-00-00     static
"""
        mapping = parse_arp_output(sample)
        self.assertEqual(
            mapping,
            {
                "10.40.104.1": "00:11:22:33:44:55",
                "10.40.104.12": "AA:BB:CC:DD:EE:01",
            },
        )

    @patch("yutovnc.arp_utils.subprocess.run")
    def test_get_arp_table_uses_no_window_flag(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="  192.168.1.20          d4-3d-7e-11-22-33     dynamic\n",
        )
        mapping = get_arp_table()
        self.assertEqual(mapping, {"192.168.1.20": "D4:3D:7E:11:22:33"})
        _, kwargs = mock_run.call_args
        expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.assertEqual(kwargs.get("creationflags"), expected_flag)

    def test_legacy_database_migration_adds_mac_address_safely(self):
        # Simulate pre-existing SQLite DB without mac_address column
        conn = sqlite3.connect(self.temp_db_path)
        conn.execute(
            """
            CREATE TABLE hosts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alias TEXT NOT NULL,
                ip TEXT NOT NULL,
                port INTEGER NOT NULL DEFAULT 5900,
                group_name TEXT NOT NULL DEFAULT 'Default',
                password_enc TEXT DEFAULT '',
                view_only INTEGER NOT NULL DEFAULT 0,
                fullscreen INTEGER NOT NULL DEFAULT 0,
                scaling TEXT DEFAULT 'auto',
                notes TEXT DEFAULT '',
                is_favorite INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_connected_at TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO hosts (alias, ip, port, group_name, created_at, updated_at)
            VALUES ('Old PC', '192.168.1.77', 5900, 'Default', '2026-01-01', '2026-01-01')
            """
        )
        conn.commit()
        conn.close()

        db = Database(self.temp_db_path)
        hosts = db.get_all_hosts()
        self.assertEqual(len(hosts), 1)
        self.assertEqual(hosts[0].alias, "Old PC")
        self.assertEqual(hosts[0].mac_address, "")

        # Verify update_host_mac works after migration
        self.assertTrue(db.update_host_mac(hosts[0].id, "aa-bb-cc-11-22-33"))
        reloaded = db.get_host_by_id(hosts[0].id)
        self.assertEqual(reloaded.mac_address, "AA:BB:CC:11:22:33")

    def test_reconcile_arp_updates_changed_ip_without_duplicating_host(self):
        db = Database(self.temp_db_path)
        enc_pw = encrypt_password_dpapi("secret123")
        h1 = Host(
            alias="Kasir Depan",
            ip="10.40.104.2",
            port=5901,
            group="Kasir / POS",
            password_enc=enc_pw,
            mac_address="AA-BB-CC-DD-EE-01",
            scaling="fit",
            view_only=True,
            notes="PC Kasir 1",
            is_favorite=True,
        )
        h1.id = db.add_host(h1)

        # Host without MAC yet, whose IP is active in ARP
        h2 = Host(alias="Lab 02", ip="10.40.104.20", port=5900, group="Lab")
        h2.id = db.add_host(h2)

        arp_map = {
            "10.40.104.55": "AA:BB:CC:DD:EE:01",  # h1 moved from .2 to .55!
            "10.40.104.20": "11:22:33:44:55:66",  # h2 backfill MAC
            "10.40.104.99": "77:88:99:AA:BB:CC",  # brand new host
        }
        scan_results = [
            ScanResult(ip="10.40.104.55", port=5900, is_open=True, latency_ms=3.2),
            ScanResult(ip="10.40.104.20", port=5900, is_open=True, latency_ms=4.1),
            ScanResult(ip="10.40.104.99", port=5900, is_open=True, hostname="NEW-PC", latency_ms=2.5),
        ]

        summary = reconcile_scan_with_arp(db, arp_map, scan_results)

        # 1. h1 IP updated without creating duplicate; all settings preserved
        all_hosts = db.get_all_hosts()
        self.assertEqual(len(all_hosts), 2)
        updated_h1 = db.get_host_by_id(h1.id)
        self.assertEqual(updated_h1.ip, "10.40.104.55")
        self.assertEqual(updated_h1.alias, "Kasir Depan")
        self.assertEqual(updated_h1.port, 5901)
        self.assertEqual(updated_h1.group, "Kasir / POS")
        self.assertEqual(updated_h1.password_enc, enc_pw)
        self.assertEqual(updated_h1.scaling, "fit")
        self.assertTrue(updated_h1.view_only)
        self.assertTrue(updated_h1.is_favorite)

        # 2. h2 MAC backfilled and matched
        updated_h2 = db.get_host_by_id(h2.id)
        self.assertEqual(updated_h2.mac_address, "11:22:33:44:55:66")
        self.assertEqual(len(summary.matched_hosts), 1)
        self.assertEqual(summary.matched_hosts[0].host_id, h2.id)

        # 3. Summary counts and newly discovered host
        self.assertEqual(len(summary.updated_hosts), 1)
        self.assertEqual(summary.updated_hosts[0].old_ip, "10.40.104.2")
        self.assertEqual(summary.updated_hosts[0].new_ip, "10.40.104.55")
        self.assertEqual(summary.mac_backfilled, 1)
        self.assertEqual(len(summary.new_hosts), 1)
        self.assertEqual(summary.new_hosts[0].ip, "10.40.104.99")
        self.assertEqual(summary.new_hosts[0].mac_address, "77:88:99:AA:BB:CC")
        self.assertIn("1 IP diperbarui otomatis (via MAC)", summary.format_banner())
        self.assertIn("1 host baru ditemukan", summary.format_banner())

    def test_suggest_scan_subnet_uses_saved_hosts_when_local_is_fallback(self):
        with patch("yutovnc.scanner.NetworkScanner.get_local_ip", return_value="192.168.1.1"):
            hosts = [
                Host(alias="A", ip="10.40.104.2"),
                Host(alias="B", ip="10.40.104.15"),
            ]
            self.assertEqual(suggest_scan_subnet(hosts), "10.40.104.0/24")

    def test_cleanup_duplicate_mac_and_without_mac_hosts(self):
        db = Database(self.temp_db_path)
        fav_id = db.add_host(Host(alias="Kasir Utama", ip="10.40.104.2", mac_address="AA:BB:CC:00:00:01", is_favorite=True))
        db.add_host(Host(alias="Kasir Duplikat", ip="10.40.104.99", mac_address="aa-bb-cc-00-00-01", is_favorite=False))
        db.add_host(Host(alias="PC Tanpa MAC 1", ip="10.40.104.50", mac_address=""))
        db.add_host(Host(alias="PC Tanpa MAC 2", ip="10.40.104.51", mac_address=""))

        dup_cnt, no_mac_cnt = db.count_mac_cleanup_candidates()
        self.assertEqual(dup_cnt, 1)
        self.assertEqual(no_mac_cnt, 2)

        removed_dup = db.delete_duplicate_hosts_by_mac()
        self.assertEqual(removed_dup, 1)
        # Favorite record is kept
        self.assertIsNotNone(db.get_host_by_id(fav_id))

        removed_nomac = db.delete_hosts_without_mac()
        self.assertEqual(removed_nomac, 2)
        remaining = db.get_all_hosts()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].id, fav_id)

    def test_main_window_unified_toolbar_mac_column_and_cleanup_button(self):
        db = Database(self.temp_db_path)
        db.add_host(Host(alias="Host-Z", ip="10.40.104.3", mac_address="CC:BB:AA:00:00:03"))
        db.add_host(Host(alias="Host-A", ip="10.40.104.2", mac_address="AA:BB:CC:00:00:01"))
        db.add_host(Host(alias="Host-NoMac", ip="10.40.104.4", mac_address=""))

        app = None
        try:
            with patch("yutovnc.ui.main_window.Database", return_value=db):
                app = MainWindow()
                app.update()
                self.assertFalse(hasattr(app, "sync_ip_btn"))
                self.assertTrue(str(app.cleanup_mac_btn).startswith(str(app.address_book_tab)))

                # Top toolbar must have Scan Jaringan and must NOT have 1-Klik Masuk
                header_texts = []
                header = app.winfo_children()[0]
                for child in header.winfo_children():
                    for btn in child.winfo_children():
                        try:
                            header_texts.append(btn.cget("text"))
                        except Exception:
                            pass
                self.assertTrue(any("Scan Jaringan" in t for t in header_texts))
                self.assertFalse(any("1-Klik Masuk" in t for t in header_texts))

                app._on_host_column_click("mac")
                macs_asc = [app.host_tree.item(iid, "values")[5] for iid in app.host_tree.get_children()]
                self.assertEqual(macs_asc, ["AA:BB:CC:00:00:01", "CC:BB:AA:00:00:03", "-"])
                self.assertTrue(app.host_tree.heading("mac", "text").endswith("▲"))
        finally:
            if app is not None:
                app.monitor.shutdown()
                app.destroy()


if __name__ == "__main__":
    unittest.main()
