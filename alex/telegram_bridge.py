"""Zero-dependency Telegram Bot bridge for Alex (bidirectional remote control + alerts).

Security:
- Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID exclusively from environment variables
  or Windows HKCU\\Environment. Never logs, prints, or stores tokens in files.
- Only accepts messages from the authorized TELEGRAM_CHAT_ID (when configured).
- Visual desktop actions over Telegram default to dry-run unless prefixed with `/live`.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

API_BASE = "https://api.telegram.org/bot"
FILE_BASE = "https://api.telegram.org/file/bot"


def _get_env_var(name: str) -> str:
    val = os.environ.get(name)
    if val and val.strip():
        return val.strip()
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
                val, _ = winreg.QueryValueEx(reg, name)
                if val and str(val).strip():
                    return str(val).strip()
        except OSError:
            pass
    return ""


def get_token() -> str:
    return _get_env_var("TELEGRAM_BOT_TOKEN")


def get_chat_id() -> str:
    return _get_env_var("TELEGRAM_CHAT_ID")


def is_configured() -> bool:
    return bool(get_token() and get_chat_id())


def _api_call(method: str, payload: dict[str, Any] | None = None, timeout: float = 35.0) -> dict[str, Any]:
    token = get_token()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN no configurado.")
    url = f"{API_BASE}{token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Telegram HTTP {exc.code}: {exc.reason}") from exc


def send_message(text: str, chat_id: str | None = None) -> bool:
    target = chat_id or get_chat_id()
    token = get_token()
    if not token or not target or not (text or "").strip():
        return False
    msg = text.strip()
    # Telegram message limit is 4096 chars
    for i in range(0, len(msg), 3900):
        chunk = msg[i : i + 3900]
        try:
            _api_call("sendMessage", {"chat_id": target, "text": chunk}, timeout=15.0)
        except Exception:
            return False
    return True


def send_photo_b64(img_b64: str, caption: str = "", chat_id: str | None = None) -> bool:
    """Send a PNG screenshot directly to Telegram using multipart/form-data (stdlib only)."""
    target = chat_id or get_chat_id()
    token = get_token()
    if not token or not target or not img_b64:
        return False
    boundary = "----AlexTelegramBoundary7f9c2a"
    img_bytes = base64.b64decode(img_b64)
    parts: list[bytes] = []
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{target}\r\n".encode("utf-8")
    )
    if caption:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption[:1000]}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"screen.png\"\r\n"
        f"Content-Type: image/png\r\n\r\n".encode("utf-8")
        + img_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    req = urllib.request.Request(
        f"{API_BASE}{token}/sendPhoto",
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25.0):
            return True
    except Exception:
        return False


def download_file_b64(file_id: str) -> tuple[str, str]:
    """Download a Telegram voice/audio file and return (base64, mime_type)."""
    info = _api_call("getFile", {"file_id": file_id}, timeout=15.0)
    file_path = (info.get("result") or {}).get("file_path") or ""
    if not file_path:
        raise RuntimeError("No se pudo obtener la ruta del archivo de audio.")
    token = get_token()
    url = f"{FILE_BASE}{token}/{file_path}"
    with urllib.request.urlopen(url, timeout=20.0) as resp:
        data = resp.read()
    mime = "audio/ogg" if file_path.endswith((".oga", ".ogg")) else "audio/mpeg"
    return base64.b64encode(data).decode("ascii"), mime


def detect_latest_chat_id() -> dict[str, Any]:
    """Helper to discover the user's chat_id right after they send /start to their bot."""
    token = get_token()
    if not token:
        return {"ok": False, "error": "Falta TELEGRAM_BOT_TOKEN."}
    try:
        resp = _api_call("getUpdates", {"limit": 10, "timeout": 1}, timeout=10.0)
        updates = resp.get("result") or []
        for upd in reversed(updates):
            msg = upd.get("message") or {}
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is not None:
                return {
                    "ok": True,
                    "chat_id": str(cid),
                    "first_name": str(chat.get("first_name") or ""),
                    "username": str(chat.get("username") or ""),
                }
        return {"ok": False, "error": "Aún no hay mensajes. Envía /start a tu bot en Telegram primero."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class TelegramListener:
    def __init__(
        self,
        on_text: Callable[[str, str], None],
        on_voice: Callable[[str, str, str], None],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self._on_text = on_text
        self._on_voice = on_voice
        self._emit = emit
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._offset = 0

    def start(self) -> bool:
        if not is_configured():
            self._emit("log", {"text": "Telegram en espera (falta token o chat_id).", "kind": "meta"})
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self._emit("log", {"text": "📲 Bot de Telegram conectado y escuchando.", "kind": "ok"})
        return True

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        allowed_chat = get_chat_id()
        while not self._stop.is_set():
            try:
                resp = _api_call(
                    "getUpdates",
                    {"offset": self._offset, "timeout": 25, "allowed_updates": ["message"]},
                    timeout=32.0,
                )
                for upd in resp.get("result") or []:
                    self._offset = max(self._offset, int(upd.get("update_id", 0)) + 1)
                    msg = upd.get("message") or {}
                    chat_id = str((msg.get("chat") or {}).get("id") or "")
                    if not chat_id or chat_id != allowed_chat:
                        # Strictly ignore unauthorized users!
                        continue
                    text = (msg.get("text") or "").strip()
                    voice = msg.get("voice") or msg.get("audio")
                    if text:
                        self._emit("log", {"text": f"📲 TG: {text}", "kind": "meta"})
                        threading.Thread(target=self._on_text, args=(text, chat_id), daemon=True).start()
                    elif voice and voice.get("file_id"):
                        self._emit("log", {"text": "📲 TG: Nota de voz recibida", "kind": "meta"})
                        threading.Thread(
                            target=self._on_voice, args=(voice["file_id"], chat_id, str(voice.get("mime_type") or "")), daemon=True
                        ).start()
            except Exception:
                self._stop.wait(4.0)
