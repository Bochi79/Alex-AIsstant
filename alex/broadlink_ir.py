"""Local BroadLink RM4 Mini IR controller for Alex (LG TV + learnable codes).

- Auto-discovers BroadLink RM devices on the local LAN (no hardcoded personal IPs/MACs).
- Generates standard LG NEC 32-bit IR packets cleanly in pure Python.
- Supports custom learned IR codes saved locally in data/ir_codes.json (gitignored).
- Note: "Lock device" must be OFF in the BroadLink mobile app for local LAN control.
"""

from __future__ import annotations

import base64
import json
import pathlib
import struct
import time
from typing import Any

DATA_DIR = pathlib.Path(__file__).resolve().parent.parent / "data"
IR_CODES_PATH = DATA_DIR / "ir_codes.json"

# Standard LG TV 32-bit NEC IR codes (MSB-first format)
LG_NEC_CODES: dict[str, int] = {
    "power": 0x20DF10EF,
    "vol_up": 0x20DF40BF,
    "vol_down": 0x20DFC03F,
    "mute": 0x20DF906F,
    "ch_up": 0x20DF00FF,
    "ch_down": 0x20DF807F,
    "input": 0x20DFD02F,
}

LABELS = {
    "power": "Encender/apagar TV LG",
    "vol_up": "Subir volumen TV LG",
    "vol_down": "Bajar volumen TV LG",
    "mute": "Silenciar TV LG",
    "ch_up": "Canal siguiente TV LG",
    "ch_down": "Canal anterior TV LG",
    "input": "Cambiar entrada TV LG",
}


def nec_to_broadlink(code32: int, repeat: int = 1) -> bytes:
    """Encode a 32-bit NEC IR code into a BroadLink IR packet (0x26 format)."""
    # BroadLink timing unit: 1 tick = 2^-15 s (~30.517 us) -> scale = 269/8192 ms ≈ 32.836 us
    def ticks(us: float) -> bytes:
        val = int(round(us * 269.0 / 8192.0))
        if val <= 255:
            return bytes([val])
        return bytes([0x00]) + struct.pack(">H", val)

    pulses = bytearray()
    # NEC leader: 9000 us mark, 4500 us space
    pulses += ticks(9000) + ticks(4500)
    for bit_idx in range(31, -1, -1):
        bit = (code32 >> bit_idx) & 1
        pulses += ticks(562.5)
        pulses += ticks(1687.5 if bit else 562.5)
    # Stop bit + trailing gap
    pulses += ticks(562.5) + ticks(39000)

    packet = bytearray([0x26, repeat & 0xFF])
    packet += struct.pack("<H", len(pulses))
    packet += pulses
    packet += b"\x0d\x05"
    # Pad to multiple of 16 bytes for AES
    while len(packet) % 16 != 0:
        packet.append(0x00)
    return bytes(packet)


def _load_custom_codes() -> dict[str, str]:
    try:
        if IR_CODES_PATH.exists():
            data = json.loads(IR_CODES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_custom_code(name: str, ir_bytes: bytes) -> None:
    codes = _load_custom_codes()
    codes[name] = base64.b64encode(ir_bytes).decode("ascii")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    IR_CODES_PATH.write_text(json.dumps(codes, indent=2), encoding="utf-8")


def _connect_device(timeout: int = 3) -> tuple[Any | None, str]:
    try:
        import broadlink
    except ImportError:
        return None, "Falta el paquete python-broadlink (pip install broadlink)."
    local_ip = ""
    try:
        from alex.network_radar import get_wifi_info

        local_ip = get_wifi_info().get("local_ip") or ""
    except Exception:
        pass
    try:
        kwargs = {"timeout": timeout}
        if local_ip:
            kwargs["local_ip_address"] = local_ip
        devs = broadlink.discover(**kwargs)
        if not devs and local_ip:
            devs = broadlink.discover(timeout=timeout)
    except Exception as exc:
        return None, f"Error buscando BroadLink: {exc}"
    if not devs:
        return None, "No encontré tu BroadLink en la red Wi-Fi."
    dev = devs[0]
    if getattr(dev, "is_locked", False):
        return None, (
            f"Tu {dev.type} ({dev.host[0]}) está bloqueado para control local. "
            "En la app BroadLink: entra al RM4 Mini → ⋮ Configuración → desactiva «Bloquear dispositivo»."
        )
    try:
        dev.auth()
        return dev, ""
    except Exception as exc:
        return None, f"No pude autenticar con {dev.type} ({dev.host[0]}): {exc}"


def send_lg_command(cmd: str = "power") -> dict[str, Any]:
    """Send an IR command to the LG TV via the local BroadLink RM4 Mini."""
    key = cmd.strip().lower()
    custom = _load_custom_codes()
    if key in custom:
        ir_bytes = base64.b64decode(custom[key])
    elif key in LG_NEC_CODES:
        ir_bytes = nec_to_broadlink(LG_NEC_CODES[key], repeat=1)
    else:
        return {"ok": False, "error": f"Comando IR desconocido: {cmd}"}

    dev, err = _connect_device(timeout=3)
    if dev is None:
        return {"ok": False, "locked": "bloqueado" in err.lower(), "error": err}
    try:
        dev.send_data(ir_bytes)
        label = LABELS.get(key, f"TV LG ({key})")
        return {"ok": True, "command": key, "device": f"{dev.type} ({dev.host[0]})", "reply": f"Listo: {label}."}
    except Exception as exc:
        return {"ok": False, "error": f"Error enviando señal IR: {exc}"}


def learn_lg_code(cmd: str = "power", wait_s: int = 12) -> dict[str, Any]:
    """Put BroadLink RM4 Mini in learning mode to capture the exact physical remote button."""
    dev, err = _connect_device(timeout=3)
    if dev is None:
        return {"ok": False, "error": err}
    try:
        dev.enter_learning()
        deadline = time.time() + wait_s
        while time.time() < deadline:
            time.sleep(0.5)
            try:
                data = dev.check_data()
                if data:
                    _save_custom_code(cmd, data)
                    return {"ok": True, "command": cmd, "bytes": len(data), "reply": f"Botón «{cmd}» aprendido y guardado."}
            except Exception:
                continue
        return {"ok": False, "error": "No se recibió señal infrarroja del control remoto."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
