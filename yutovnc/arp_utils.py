"""Windows ARP table and MAC address utilities for YutoVNC."""

import ipaddress
import re
import subprocess
from typing import Dict, Optional

_MAC_LINE_RE = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})\b"
)


def normalize_mac_address(mac: Optional[str]) -> str:
    """Normalize a MAC address to uppercase colon-separated format (AA:BB:CC:DD:EE:FF).

    Returns an empty string if the input does not contain 12 hexadecimal digits.
    """
    if not mac:
        return ""
    hex_chars = re.sub(r"[^0-9a-fA-F]", "", str(mac))
    if len(hex_chars) != 12:
        return ""
    upper = hex_chars.upper()
    return ":".join(upper[i:i + 2] for i in range(0, 12, 2))


def is_valid_unicast_mac(mac: Optional[str]) -> bool:
    """Return True if normalized MAC is a valid non-zero, non-broadcast unicast MAC."""
    norm = normalize_mac_address(mac)
    if not norm:
        return False
    if norm in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
        return False
    first_octet = int(norm[:2], 16)
    # Least significant bit of first octet is 1 for multicast/broadcast MACs
    return (first_octet & 1) == 0


def parse_arp_output(output: str) -> Dict[str, str]:
    """Parse `arp -a` output into a mapping of {ip_address: normalized_mac}."""
    mapping: Dict[str, str] = {}
    if not output:
        return mapping

    for line in output.splitlines():
        match = _MAC_LINE_RE.match(line)
        if not match:
            continue
        raw_ip, raw_mac = match.groups()
        try:
            ip_obj = ipaddress.IPv4Address(raw_ip)
        except ValueError:
            continue

        if ip_obj.is_multicast or ip_obj.is_loopback or ip_obj.is_unspecified:
            continue
        if raw_ip.endswith(".255"):
            continue

        norm_mac = normalize_mac_address(raw_mac)
        if not is_valid_unicast_mac(norm_mac):
            continue

        mapping[str(ip_obj)] = norm_mac

    return mapping


def get_arp_table(timeout: float = 5.0) -> Dict[str, str]:
    """Read the Windows ARP cache (`arp -a`) silently without spawning a console window."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["arp", "-a"],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=flags,
        )
        if res.returncode != 0 or not res.stdout:
            return {}
        return parse_arp_output(res.stdout)
    except Exception:
        return {}


def get_mac_for_ip(ip: str, timeout: float = 5.0) -> str:
    """Look up normalized MAC address for a single IPv4 address from Windows ARP cache."""
    clean_ip = (ip or "").strip()
    if not clean_ip:
        return ""
    return get_arp_table(timeout=timeout).get(clean_ip, "")


def ping_host_silent(ip: str, timeout_ms: int = 250) -> bool:
    """Send a single silent ICMP echo request to populate the OS ARP cache."""
    clean_ip = (ip or "").strip()
    if not clean_ip:
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["ping", "-n", "1", "-w", str(max(50, int(timeout_ms))), clean_ip],
            capture_output=True,
            text=True,
            timeout=max(1.0, timeout_ms / 1000.0 + 1.0),
            creationflags=flags,
        )
        return res.returncode == 0
    except Exception:
        return False
