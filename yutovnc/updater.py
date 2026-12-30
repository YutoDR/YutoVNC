"""Auto-update checker and silent installer runner for YutoVNC via GitHub Releases."""

from dataclasses import dataclass
import json
import os
import re
import subprocess
import tempfile
from typing import Callable, Optional, Tuple
import urllib.error
import urllib.request

from yutovnc import APP_VERSION

GITHUB_LATEST_RELEASE_URL = "https://api.github.com/repos/YutoDR/YutoVNC/releases/latest"
INSTALLER_ASSET_NAME = "Setup_YutoVNC.exe"


@dataclass
class UpdateInfo:
    tag_name: str
    release_name: str
    download_url: str
    asset_name: str
    asset_size: int = 0
    release_notes: str = ""
    html_url: str = ""


def parse_version(version_str: Optional[str]) -> Tuple[int, ...]:
    """Normalize a version tag (e.g. 'v1.10.0') into a tuple of integers."""
    if not version_str:
        return ()
    cleaned = str(version_str).strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:].strip()
    match = re.match(r"^(\d+(?:\.\d+)*)", cleaned)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer_version(remote_tag: Optional[str], local_version: Optional[str] = APP_VERSION) -> bool:
    """Return True if remote_tag represents a strictly newer version than local_version."""
    remote_parts = parse_version(remote_tag)
    local_parts = parse_version(local_version)
    if not remote_parts or not local_parts:
        return False

    max_len = max(len(remote_parts), len(local_parts))
    remote_padded = remote_parts + (0,) * (max_len - len(remote_parts))
    local_padded = local_parts + (0,) * (max_len - len(local_parts))
    return remote_padded > local_padded


def _select_installer_asset(assets: list) -> Tuple[str, str, int]:
    """Pick Setup_YutoVNC.exe (or fallback .exe installer) from GitHub release assets."""
    if not isinstance(assets, list):
        return "", "", 0

    fallback = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        size = int(asset.get("size") or 0)
        if not url:
            continue
        if name.lower() == INSTALLER_ASSET_NAME.lower():
            return name, url, size
        if fallback is None and name.lower().endswith(".exe"):
            fallback = (name, url, size)

    return fallback if fallback else ("", "", 0)


def check_for_updates(
    current_version: str = APP_VERSION,
    timeout: float = 4.0,
    endpoint_url: str = GITHUB_LATEST_RELEASE_URL,
) -> Optional[UpdateInfo]:
    """Query GitHub latest release API and return UpdateInfo if a newer version exists."""
    req = urllib.request.Request(
        endpoint_url,
        headers={
            "User-Agent": f"YutoVNC/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None

    tag_name = str(payload.get("tag_name") or "").strip()
    if not is_newer_version(tag_name, current_version):
        return None

    asset_name, download_url, asset_size = _select_installer_asset(payload.get("assets", []))
    if not download_url:
        return None

    return UpdateInfo(
        tag_name=tag_name,
        release_name=str(payload.get("name") or tag_name).strip(),
        download_url=download_url,
        asset_name=asset_name or INSTALLER_ASSET_NAME,
        asset_size=asset_size,
        release_notes=str(payload.get("body") or "").strip(),
        html_url=str(payload.get("html_url") or "").strip(),
    )


def download_installer(
    download_url: str,
    asset_name: str = INSTALLER_ASSET_NAME,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 30.0,
) -> str:
    """Download the release installer into %TEMP% and return the saved file path."""
    safe_name = os.path.basename(asset_name or INSTALLER_ASSET_NAME) or INSTALLER_ASSET_NAME
    dest_path = os.path.join(tempfile.gettempdir(), safe_name)
    part_path = dest_path + ".part"

    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": f"YutoVNC/{APP_VERSION}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total_header = resp.headers.get("Content-Length") if resp.headers else None
            total_bytes = int(total_header) if total_header and total_header.isdigit() else 0
            downloaded = 0

            with open(part_path, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if on_progress:
                        on_progress(downloaded, total_bytes)

        os.replace(part_path, dest_path)
    except Exception:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        raise

    return dest_path


def launch_silent_installer(installer_path: str) -> subprocess.Popen:
    """Run downloaded Inno Setup installer silently and close running app instances."""
    return subprocess.Popen([installer_path, "/SILENT", "/CLOSEAPPLICATIONS"])
