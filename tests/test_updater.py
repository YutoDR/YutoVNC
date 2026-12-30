"""Unit tests for YutoVNC GitHub Releases auto-updater and installer firewall rules."""

import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from yutovnc import APP_VERSION
from yutovnc.ui.main_window import MainWindow
from yutovnc.ui.update_dialog import UpdateDialog
from yutovnc.updater import (
    UpdateInfo,
    check_for_updates,
    download_installer,
    is_newer_version,
    launch_silent_installer,
    parse_version,
)


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestUpdaterAndFirewall(unittest.TestCase):
    def test_version_parsing_and_comparison(self):
        self.assertEqual(parse_version("v1.1.0"), (1, 1, 0))
        self.assertEqual(parse_version("V1.10.0"), (1, 10, 0))
        self.assertEqual(parse_version("1.2.3-beta"), (1, 2, 3))
        self.assertEqual(parse_version("invalid"), ())

        self.assertTrue(is_newer_version("v1.10.0", "v1.1.0"))
        self.assertTrue(is_newer_version("V1.2.0", "1.1.0"))
        self.assertFalse(is_newer_version("v1.1.0", "v1.1.0"))
        self.assertFalse(is_newer_version("1.1", "v1.1.0"))
        self.assertFalse(is_newer_version("v1.0.9", "v1.1.0"))

    @patch("yutovnc.updater.urllib.request.urlopen")
    def test_check_for_updates_returns_info_when_newer_and_has_installer(self, mock_urlopen):
        payload = {
            "tag_name": "v1.10.0",
            "name": "YutoVNC v1.10.0",
            "body": "- Auto-update support\n- Firewall setup",
            "html_url": "https://github.com/YutoDR/YutoVNC/releases/tag/v1.10.0",
            "assets": [
                {
                    "name": "Setup_YutoVNC.exe",
                    "browser_download_url": "https://github.com/YutoDR/YutoVNC/releases/download/v1.10.0/Setup_YutoVNC.exe",
                    "size": 12345678,
                }
            ],
        }
        mock_urlopen.return_value = _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

        info = check_for_updates(current_version=APP_VERSION)
        self.assertIsNotNone(info)
        self.assertEqual(info.tag_name, "v1.10.0")
        self.assertEqual(info.asset_name, "Setup_YutoVNC.exe")
        self.assertTrue(info.download_url.endswith("Setup_YutoVNC.exe"))

    @patch("yutovnc.updater.urllib.request.urlopen")
    def test_check_for_updates_returns_none_offline_or_same_version(self, mock_urlopen):
        mock_urlopen.side_effect = OSError("Network unreachable")
        self.assertIsNone(check_for_updates(current_version=APP_VERSION))

        mock_urlopen.side_effect = None
        same_payload = {
            "tag_name": APP_VERSION,
            "assets": [{"name": "Setup_YutoVNC.exe", "browser_download_url": "https://example.com/Setup_YutoVNC.exe"}],
        }
        mock_urlopen.return_value = _FakeHTTPResponse(json.dumps(same_payload).encode("utf-8"))
        self.assertIsNone(check_for_updates(current_version=APP_VERSION))

    @patch("yutovnc.updater.urllib.request.urlopen")
    def test_download_installer_to_temp_and_launch_silent(self, mock_urlopen):
        fake_bytes = b"MZ" + b"\x00" * 1024
        mock_urlopen.return_value = _FakeHTTPResponse(
            fake_bytes,
            headers={"Content-Length": str(len(fake_bytes))},
        )
        progress_calls = []

        path = download_installer(
            "https://example.com/Setup_YutoVNC.exe",
            asset_name="Setup_YutoVNC.exe",
            on_progress=lambda d, t: progress_calls.append((d, t)),
        )
        try:
            self.assertEqual(os.path.dirname(os.path.abspath(path)), os.path.abspath(tempfile.gettempdir()))
            self.assertTrue(os.path.exists(path))
            self.assertEqual(os.path.getsize(path), len(fake_bytes))
            self.assertTrue(progress_calls)
            self.assertEqual(progress_calls[-1], (len(fake_bytes), len(fake_bytes)))

            with patch("yutovnc.updater.subprocess.Popen") as mock_popen:
                launch_silent_installer(path)
                mock_popen.assert_called_once_with([path, "/SILENT", "/CLOSEAPPLICATIONS"])
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_installer_iss_contains_firewall_run_and_uninstall_rules(self):
        iss_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "installer.iss")
        with open(iss_path, encoding="utf-8") as f:
            content = f.read()

        self.assertIn("[Run]", content)
        self.assertIn("[UninstallRun]", content)

        run_section = content[content.index("[Run]"):content.index("[UninstallRun]")]
        self.assertIn('name=""YutoVNC Engine""', run_section)
        self.assertIn(r'{app}\bin\tvnviewer.exe', run_section)
        self.assertIn('name=""YutoVNC App""', run_section)
        self.assertIn(r'{app}\{#MyAppExeName}', run_section)
        self.assertIn("Flags: runhidden", run_section)

        # Firewall rules must appear before launching YutoVNC in [Run]
        idx_engine = run_section.index('add rule name=""YutoVNC Engine""')
        idx_app = run_section.index('add rule name=""YutoVNC App""')
        idx_launch = run_section.index('Filename: "{app}\\{#MyAppExeName}"')
        self.assertLess(idx_engine, idx_launch)
        self.assertLess(idx_app, idx_launch)

        uninst_section = content[content.index("[UninstallRun]"):]
        self.assertIn('delete rule name=""YutoVNC Engine""', uninst_section)
        self.assertIn('delete rule name=""YutoVNC App""', uninst_section)
        self.assertIn("Flags: runhidden", uninst_section)

    @patch("yutovnc.ui.main_window.check_for_updates", return_value=None)
    def test_update_dialog_downloads_launches_silent_and_closes_app(self, _mock_chk):
        app = MainWindow()
        try:
            app.update()
            info = UpdateInfo(
                tag_name="v1.2.0",
                release_name="YutoVNC v1.2.0",
                download_url="https://github.com/YutoDR/YutoVNC/releases/download/v1.2.0/Setup_YutoVNC.exe",
                asset_name="Setup_YutoVNC.exe",
                asset_size=1024,
                release_notes="Perbaikan bug & auto-update",
            )
            closed_flag = []
            dlg = UpdateDialog(app, info, on_install_started=lambda: closed_flag.append(True))
            dlg.update()

            with patch("yutovnc.ui.update_dialog.download_installer", return_value=r"C:\Temp\Setup_YutoVNC.exe") as mock_dl, \
                 patch("yutovnc.ui.update_dialog.launch_silent_installer") as mock_launch:
                dlg._start_download_and_install()
                import time
                deadline = time.time() + 3.0
                while not closed_flag and time.time() < deadline:
                    app.update()
                    time.sleep(0.02)

                mock_dl.assert_called_once()
                mock_launch.assert_called_once_with(r"C:\Temp\Setup_YutoVNC.exe")
                self.assertEqual(closed_flag, [True])
        finally:
            try:
                app._on_closing()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
