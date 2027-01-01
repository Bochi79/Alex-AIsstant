"""Lightweight local Wi-Fi / LAN device discovery for Alex (Windows 11, read-only).

Uses only standard Windows tools (netsh, arp -a, parallel ICMP ping sweep) and
stdlib hostname resolution. Zero external dependencies, zero port scanning.
Custom device aliases are saved locally in data/network_devices.json (gitignored).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import pathlib
import re
import socket
import subprocess
from typing import Any

DATA_DIR = pathlib.Path(__file__).resolve().parent.parent / "data"
DEVICES_PATH = DATA_DIR / "network_devices.json"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Common MAC OUI prefixes for quick friendly labels (first 3 bytes, uppercase hex)
OUI_VENDORS = {
    "00:1A:79": "HP", "3C:D9:2B": "HP", "D4:C9:EF": "HP", "64:51:06": "HP",
    "DC:A6:32": "Raspberry Pi", "B8:27:EB": "Raspberry Pi", "E4:5F:01": "Raspberry Pi",
    "F0:18:98": "Apple", "AC:BC:32": "Apple", "A4:83:E7": "Apple", "3C:06:30": "Apple",
    "14:98:77": "Apple", "28:CF:E9": "Apple", "B8:E8:56": "Apple", "70:48:0F": "Apple",
    "D8:BB:C1": "Samsung", "5C:3C:27": "Samsung", "BC:14:85": "Samsung", "FC:F1:36": "Samsung",
    "64:16:66": "Google/Nest", "F4:F5:D8": "Google", "A4:77:33": "Google/Chromecast",
    "50:C7:BF": "TP-Link", "C0:25:E9": "TP-Link", "AC:84:C6": "TP-Link", "98:DA:C4": "TP-Link",
    "24:0A:C4": "Espressif IoT", "30:AE:A4": "Espressif IoT", "A4:CF:12": "Espressif IoT",
    "34:CE:00": "Xiaomi", "64:CC:2E": "Xiaomi", "7C:1D:D9": "Xiaomi",
    "B0:C5:54": "D-Link", "10:FE:ED": "TP-Link", "E8:48:B8": "TP-Link",
    "88:75:98": "Roku", "D8:31:34": "Roku",
    "00:1B:63": "Apple", "C8:69:CD": "Apple", "20:DF:B9": "Google",
    "68:54:5A": "Amazon", "44:65:0D": "Amazon", "74:C2:46": "Amazon",
    "48:A4:72": "Intel", "94:65:9C": "Intel", "A4:34:D9": "Intel", "34:13:E8": "Intel",
    "00:E0:4C": "Realtek", "54:EE:75": "Lenovo", "18:CF:5E": "Liteon/HP",
    # Discovered home network manufacturers
    "E8:65:D4": "Tenda Mesh", "F8:D0:27": "Epson Printer",
    "D8:BE:65": "Amazon", "F0:F0:A4": "Amazon", "C8:6C:3D": "Amazon",
    "3C:5C:C4": "Amazon", "DC:54:D7": "Amazon",
    "50:5B:C2": "Liteon", "2C:FD:AB": "Motorola",
    "3C:BD:3E": "Xiaomi", "24:DF:A7": "BroadLink IR", "BC:DD:C2": "Espressif IoT",
}


def load_aliases() -> dict[str, str]:
    try:
        if DEVICES_PATH.exists():
            data = json.loads(DEVICES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_alias(mac_or_ip: str, alias: str) -> dict[str, str]:
    key = mac_or_ip.strip().lower().replace("-", ":")
    aliases = load_aliases()
    if alias.strip():
        aliases[key] = alias.strip()
    else:
        aliases.pop(key, None)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DEVICES_PATH.write_text(json.dumps(aliases, ensure_ascii=False, indent=2), encoding="utf-8")
    return aliases


def get_wifi_info() -> dict[str, str]:
    info = {"ssid": "", "local_ip": "", "gateway": ""}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        info["local_ip"] = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["netsh", "wlan", "show", "interfaces"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=5, creationflags=CREATE_NO_WINDOW,
            ).stdout
            for line in out.splitlines():
                m = re.match(r"^\s*SSID\s*:\s*(.+)$", line, re.IGNORECASE)
                if m and "BSSID" not in line.upper():
                    info["ssid"] = m.group(1).strip()
                    break
        except Exception:
            pass
        try:
            out = subprocess.run(
                ["ipconfig"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=5, creationflags=CREATE_NO_WINDOW,
            ).stdout
            m = re.search(r"Puerta de enlace predeterminada.*?:?\s+(\d+\.\d+\.\d+\.\d+)|Default Gateway.*?:?\s+(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                info["gateway"] = (m.group(1) or m.group(2) or "").strip()
        except Exception:
            pass
    return info


def _ping_one(ip: str) -> None:
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["ping", "-n", "1", "-w", "160", ip],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW, timeout=1.5,
        )
    except Exception:
        pass


def _resolve_hostname(ip: str) -> str:
    try:
        socket.setdefaulttimeout(0.6)
        name, _, _ = socket.gethostbyaddr(ip)
        return name.split(".")[0] if name else ""
    except Exception:
        return ""


def _vendor_from_mac(mac: str) -> str:
    parts = mac.upper().split(":")
    if len(parts) >= 3:
        prefix = ":".join(parts[:3])
        return OUI_VENDORS.get(prefix, "")
    return ""


def scan_network(deep_sweep: bool = True) -> dict[str, Any]:
    """Scan the local /24 LAN/Wi-Fi subnet cleanly and return discovered devices."""
    wifi = get_wifi_info()
    local_ip = wifi.get("local_ip") or ""
    gateway = wifi.get("gateway") or ""
    prefix = ".".join(local_ip.split(".")[:3]) if local_ip.count(".") == 3 else ""

    # Parallel lightweight ping sweep to wake sleeping devices in ARP cache
    if deep_sweep and prefix:
        ips = [f"{prefix}.{i}" for i in range(1, 255) if f"{prefix}.{i}" != local_ip]
        with concurrent.futures.ThreadPoolExecutor(max_workers=48) as ex:
            list(ex.map(_ping_one, ips))

    devices: dict[str, dict[str, Any]] = {}
    aliases = load_aliases()

    if local_ip:
        devices[local_ip] = {
            "ip": local_ip,
            "mac": "local",
            "hostname": socket.gethostname(),
            "vendor": "Esta laptop",
            "alias": aliases.get(local_ip.lower(), "Mi HP EliteBook"),
            "is_gateway": False,
            "is_self": True,
        }

    # Parse Windows ARP table
    try:
        out = subprocess.run(
            ["arp", "-a"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=6, creationflags=CREATE_NO_WINDOW,
        ).stdout
        for line in out.splitlines():
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\S+)", line)
            if not m:
                continue
            ip, mac_raw, _kind = m.groups()
            mac = mac_raw.lower().replace("-", ":")
            if mac == "ff:ff:ff:ff:ff:ff" or ip.startswith(("224.", "239.")) or ip.endswith(".255"):
                continue
            if prefix and not ip.startswith(prefix + "."):
                continue
            if ip in devices:
                continue
            devices[ip] = {
                "ip": ip,
                "mac": mac,
                "hostname": "",
                "vendor": _vendor_from_mac(mac),
                "alias": aliases.get(mac) or aliases.get(ip.lower(), ""),
                "is_gateway": ip == gateway,
                "is_self": False,
            }
    except Exception:
        pass

    # Resolve hostnames in parallel (fast)
    target_ips = [ip for ip, d in devices.items() if not d.get("is_self")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        names = dict(zip(target_ips, ex.map(_resolve_hostname, target_ips)))
    for ip, hn in names.items():
        if hn:
            devices[ip]["hostname"] = hn

    sorted_list = sorted(devices.values(), key=lambda d: [int(p) for p in d["ip"].split(".")])
    lines: list[str] = []
    for d in sorted_list:
        label = d["alias"] or d["hostname"] or ("Router / Gateway" if d["is_gateway"] else (d["vendor"] or "Dispositivo"))
        extra = f" · {d['vendor']}" if d["vendor"] and d["vendor"] not in label else ""
        lines.append(f"• {d['ip']} — {label}{extra}")

    ssid_txt = f" ({wifi['ssid']})" if wifi["ssid"] else ""
    summary = f"Detecté {len(sorted_list)} dispositivos en tu red{ssid_txt}:\n" + "\n".join(lines)
    return {
        "ok": True,
        "ssid": wifi["ssid"],
        "local_ip": local_ip,
        "gateway": gateway,
        "count": len(sorted_list),
        "devices": sorted_list,
        "summary": summary,
    }
