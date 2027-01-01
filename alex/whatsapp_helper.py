"""Safe WhatsApp Desktop reader and reply suggester using Gemini Vision.

- Captures the visible WhatsApp window via native Windows .NET CopyFromScreen
  (zero extra packages, zero scraping, zero credentials, zero ban risk).
- Never auto-sends messages: only copies or drafts text when the user clicks.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import time
from typing import Any

from alex.gemini_engine import TEXT_MODELS, _call_with_fallback, _extract_text, _parse_json

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
SW_RESTORE = 9


def _find_whatsapp_window() -> tuple[int, tuple[int, int, int, int] | None]:
    if os.name != "nt":
        return 0, None
    user32 = ctypes.windll.user32
    found: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title == "WhatsApp" or "WhatsApp" in title:
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            area = max(0, r.right - r.left) * max(0, r.bottom - r.top)
            if area > 40000:
                found.append((area, int(hwnd)))
        return True

    user32.EnumWindows(_enum_cb, 0)
    if not found:
        return 0, None
    found.sort(reverse=True)
    hwnd = found[0][1]
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return hwnd, (r.left, r.top, r.right, r.bottom)


def focus_whatsapp() -> tuple[int, tuple[int, int, int, int] | None]:
    hwnd, rect = _find_whatsapp_window()
    if not hwnd and os.name == "nt":
        # Bring UWP WhatsApp Desktop out of tray / launch it if minimized
        try:
            os.startfile("whatsapp:")
            for _ in range(12):
                time.sleep(0.25)
                hwnd, rect = _find_whatsapp_window()
                if hwnd:
                    break
        except Exception:
            pass
    if hwnd and os.name == "nt":
        user32 = ctypes.windll.user32
        user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        time.sleep(0.35)
        r = wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
        rect = (r.left, r.top, r.right, r.bottom)
    return hwnd, rect


def capture_region_png_b64(rect: tuple[int, int, int, int] | None = None) -> str:
    """Capture screen region (or full primary screen) as base64 PNG via .NET."""
    if os.name != "nt":
        raise RuntimeError("Solo disponible en Windows.")
    if rect:
        l, t, r, b = rect
        w = max(200, r - l)
        h = max(200, b - t)
        cap_block = f"$x={l}; $y={t}; $w={w}; $h={h}"
    else:
        cap_block = (
            "$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds;"
            "$x=$b.X; $y=$b.Y; $w=$b.Width; $h=$b.Height"
        )
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        f"{cap_block};"
        "$bmp=New-Object System.Drawing.Bitmap($w,$h);"
        "$g=[System.Drawing.Graphics]::FromImage($bmp);"
        "$g.CopyFromScreen($x,$y,0,0,$bmp.Size);"
        "$ms=New-Object System.IO.MemoryStream;"
        "$bmp.Save($ms,[System.Drawing.Imaging.ImageFormat]::Png);"
        "$g.Dispose(); $bmp.Dispose();"
        "[Convert]::ToBase64String($ms.ToArray())"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=CREATE_NO_WINDOW,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or len(out) < 200:
        raise RuntimeError(proc.stderr or "No se pudo capturar la pantalla de WhatsApp.")
    return out


def read_and_suggest(focus_first: bool = True) -> dict[str, Any]:
    """Focus WhatsApp Desktop, read visible chats/messages via Gemini Vision, suggest replies."""
    hwnd, rect = focus_whatsapp() if focus_first else _find_whatsapp_window()
    used_window = hwnd != 0
    try:
        img_b64 = capture_region_png_b64(rect if used_window else None)
    except Exception as exc:
        return {"ok": False, "error": f"No pude capturar WhatsApp: {exc}"}

    prompt = (
        "Analiza esta captura de pantalla de WhatsApp (app de escritorio o web). "
        "Identifica la conversación abierta o los chats no leídos visibles. "
        "Responde ÚNICAMENTE con un objeto JSON válido en español:\n"
        "{\n"
        '  "sender": "<nombre del contacto o grupo principal>",\n'
        '  "summary": "<resumen claro y breve (1-3 frases) de los últimos mensajes recibidos o no leídos>",\n'
        '  "suggestions": [\n'
        '    {"label": "Rápida", "text": "<respuesta corta y directa>"},\n'
        '    {"label": "Cercana", "text": "<respuesta amigable>"},\n'
        '    {"label": "Formal", "text": "<respuesta profesional/educada>"}\n'
        "  ]\n"
        "}\n"
        "Si NO se ve ninguna conversación de WhatsApp abierta en la captura, indica "
        'sender="", summary="No veo una conversación de WhatsApp visible en pantalla. Abre el chat que quieras revisar." '
        "y suggestions=[]."
    )
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": prompt},
                {"inlineData": {"mimeType": "image/png", "data": img_b64}},
            ],
        }],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 450,
            "responseMimeType": "application/json",
        },
    }
    try:
        model, resp = _call_with_fallback(TEXT_MODELS, payload, timeout=28.0)
        raw = _extract_text(resp)
        parsed = _parse_json(raw) or {}
        return {
            "ok": True,
            "found_window": used_window,
            "model": model,
            "sender": str(parsed.get("sender") or "").strip(),
            "summary": str(parsed.get("summary") or raw or "No pude interpretar el chat.").strip(),
            "suggestions": parsed.get("suggestions") if isinstance(parsed.get("suggestions"), list) else [],
        }
    except Exception as exc:
        return {"ok": False, "error": f"Error Gemini Vision: {exc}"}


def copy_text_to_clipboard(text: str) -> bool:
    if os.name != "nt":
        return False
    ps = "$t = [Console]::In.ReadToEnd(); Set-Clipboard -Value $t"
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            input=text,
            text=True,
            encoding="utf-8",
            creationflags=CREATE_NO_WINDOW,
            timeout=6,
        )
        return True
    except Exception:
        return False


def draft_reply_in_whatsapp(text: str) -> dict[str, Any]:
    """Copy reply and paste into WhatsApp input box WITHOUT pressing Enter."""
    clean = (text or "").strip()
    if not clean:
        return {"ok": False, "error": "Respuesta vacía."}
    copy_text_to_clipboard(clean)
    hwnd, _ = focus_whatsapp()
    if not hwnd:
        return {"ok": True, "pasted": False, "note": "Copiado al portapapeles (abre WhatsApp para pegar)."}
    # Send Ctrl+V via Win32 keybd_event (no Enter!)
    try:
        user32 = ctypes.windll.user32
        VK_CONTROL = 0x11
        VK_V = 0x56
        KEYEVENTF_KEYUP = 0x0002
        time.sleep(0.25)
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_V, 0, 0, 0)
        time.sleep(0.05)
        user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        return {"ok": True, "pasted": True, "note": "Escrito en WhatsApp (revisa y pulsa Enter tú para enviar)."}
    except Exception:
        return {"ok": True, "pasted": False, "note": "Copiado al portapapeles. Pega con Ctrl+V."}
