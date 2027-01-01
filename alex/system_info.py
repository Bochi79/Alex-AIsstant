"""Lightweight Win32 / stdlib system status report for Alex (no extra dependencies)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime as dt
import os
import shutil
from typing import Any


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def get_active_window_title() -> str:
    if os.name != "nt":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


def get_system_status() -> dict[str, Any]:
    now = dt.datetime.now()
    info: dict[str, Any] = {
        "time": now.strftime("%H:%M"),
        "date": now.strftime("%Y-%m-%d"),
        "ram_percent": None,
        "ram_used_gb": None,
        "ram_total_gb": None,
        "disk_free_gb": None,
        "disk_total_gb": None,
        "battery_percent": None,
        "charging": None,
        "active_window": get_active_window_title(),
    }
    try:
        drive = os.environ.get("SystemDrive", "C:") + "\\"
        du = shutil.disk_usage(drive)
        info["disk_free_gb"] = round(du.free / (1024**3), 1)
        info["disk_total_gb"] = round(du.total / (1024**3), 1)
    except Exception:
        pass

    if os.name == "nt":
        try:
            mem = _MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                total = mem.ullTotalPhys / (1024**3)
                avail = mem.ullAvailPhys / (1024**3)
                info["ram_percent"] = int(mem.dwMemoryLoad)
                info["ram_total_gb"] = round(total, 1)
                info["ram_used_gb"] = round(total - avail, 1)
        except Exception:
            pass
        try:
            ps = _SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
                if 0 <= ps.BatteryLifePercent <= 100:
                    info["battery_percent"] = int(ps.BatteryLifePercent)
                if ps.ACLineStatus in (0, 1):
                    info["charging"] = ps.ACLineStatus == 1
        except Exception:
            pass

    parts = [f"Son las {info['time']}."]
    if info["battery_percent"] is not None:
        ch = " (cargando)" if info["charging"] else ""
        parts.append(f"Batería al {info['battery_percent']}%{ch}.")
    if info["ram_percent"] is not None:
        parts.append(f"RAM en {info['ram_percent']}% ({info['ram_used_gb']}/{info['ram_total_gb']} GB).")
    if info["disk_free_gb"] is not None:
        parts.append(f"Disco C con {info['disk_free_gb']} GB libres.")
    info["summary"] = " ".join(parts)
    return info
