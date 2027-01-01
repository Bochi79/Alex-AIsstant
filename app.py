"""ALEX — Unified Desktop AI Assistant for Windows 11.

Combines the best of:
- Holographic floating HUD (Always-on-Top, stealth capture hiding, dual male/female themes)
- Google Gemini (smart router, single-call voice input with VAD, fast male/female TTS)
- Freefall 0.4.0 (visual desktop control with interactive [confirm] buttons)
- Google Antigravity SDK (coding tasks, project review, persistent memory & scheduled alerts)
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os
import pathlib
import queue
import threading
import time
from typing import Any

if os.name == "nt":
    import winsound

import webview

from alex import antigravity_bridge, broadlink_ir, memory, network_radar, system_info, telegram_bridge, whatsapp_helper
from alex.freefall_bridge import FreefallBridge, find_freefall_exe
from alex.gemini_engine import (
    VOICE_PRESETS,
    describe_screen,
    fast_local_route,
    get_api_key,
    route_audio,
    route_text,
    synthesize_speech,
)

BASE_DIR = pathlib.Path(__file__).resolve().parent
UI_PATH = BASE_DIR / "ui" / "index.html"
APP_TITLE = "ALEX Assistant HUD"

EXPANDED_W, EXPANDED_H = 448, 704
COMPACT_W, COMPACT_H = 122, 130

# Win32 constants
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x00000002
SW_RESTORE = 9
SWP_SHOWWINDOW = 0x0040
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
HOTKEY_SHOW_ID = 0x414C
HOTKEY_VOICE_ID = 0x4156


def _apply_win32_style(hwnd: int, stealth: bool = True, opacity: float = 0.96) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    ok_stealth = False
    try:
        flag = WDA_EXCLUDEFROMCAPTURE if stealth else WDA_NONE
        ok_stealth = bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(flag))) and stealth
    except Exception:
        pass
    try:
        pref = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), wintypes.DWORD(DWMWA_WINDOW_CORNER_PREFERENCE), ctypes.byref(pref), ctypes.sizeof(pref)
        )
    except Exception:
        pass
    try:
        ex = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
        user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, ex | WS_EX_LAYERED)
        user32.SetLayeredWindowAttributes(wintypes.HWND(hwnd), 0, int(round(opacity * 255)), LWA_ALPHA)
    except Exception:
        pass
    return ok_stealth


def _work_area() -> tuple[int, int, int, int]:
    if os.name != "nt":
        return (0, 0, 1920, 1080)
    r = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    return (r.left, r.top, r.right, r.bottom)


def _find_hwnd(window: webview.Window | None) -> int:
    if window is not None:
        try:
            native = getattr(window, "native", None)
            if native is not None and hasattr(native, "Handle"):
                return int(native.Handle.ToInt64())
        except Exception:
            pass
    if os.name == "nt":
        try:
            return int(ctypes.windll.user32.FindWindowW(None, APP_TITLE))
        except Exception:
            pass
    return 0


class AlexAPI:
    def __init__(self) -> None:
        self._window: webview.Window | None = None
        self._hwnd = 0
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._settings = memory.load_settings()
        self._history = memory.load_history()
        self._bridge = FreefallBridge(self._emit)
        self._compact = False
        self._hotkey_label = "Ctrl + Espacio"
        self._hotkey_tid = 0
        self._stop_alert_event = threading.Event()
        self._telegram = telegram_bridge.TelegramListener(
            on_text=self._handle_telegram_text,
            on_voice=self._handle_telegram_voice,
            emit=self._emit,
        )

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def _emit(self, etype: str, data: dict[str, Any]) -> None:
        self._events.put({"type": etype, "data": data})

    def _active_voice(self) -> str:
        gender = self._settings.get("voice_gender", "male")
        if gender == "female":
            return str(self._settings.get("voice_female") or "Aoede")
        return str(self._settings.get("voice_male") or "Charon")

    def _record(self, role: str, text: str, mode: str = "chat") -> None:
        entry = {"role": role, "text": text, "mode": mode, "time": time.strftime("%H:%M")}
        self._history.append(entry)
        self._history = self._history[-100:]
        memory.save_history(self._history)
        self._emit("history_add", entry)

    def _auto_allow_mic_webview2(self) -> None:
        """Auto-approve WebView2 microphone permission requests for our local HUD."""
        try:
            native = getattr(self._window, "native", None)
            if native is None:
                return
            from Microsoft.Web.WebView2.Core import (
                CoreWebView2PermissionKind,
                CoreWebView2PermissionState,
            )

            def _attach() -> None:
                wv = getattr(native, "browser", None)
                inner = getattr(wv, "webview", None) if wv is not None else None
                core = getattr(inner, "CoreWebView2", None) if inner is not None else None
                if core is None:
                    return

                def _on_perm(_sender, args) -> None:
                    try:
                        if args.PermissionKind == CoreWebView2PermissionKind.Microphone:
                            args.State = CoreWebView2PermissionState.Allow
                    except Exception:
                        pass

                core.PermissionRequested += _on_perm
                self._emit("log", {"text": "Micrófono autorizado en WebView2.", "kind": "ok"})

            if hasattr(native, "Invoke"):
                from System import Action

                native.Invoke(Action(_attach))
            else:
                _attach()
        except Exception:
            # Even if hook isn't exposed, ui/app.js now keeps one single persistent MediaStream
            pass

    def _setup_native(self) -> None:
        for _ in range(30):
            h = _find_hwnd(self._window)
            if h:
                self._hwnd = h
                break
            time.sleep(0.1)
        if self._hwnd:
            st = _apply_win32_style(self._hwnd, stealth=bool(self._settings.get("stealth", True)))
            self._emit("stealth_status", {"enabled": st})
        self._auto_allow_mic_webview2()
        threading.Thread(target=self._hotkey_loop, daemon=True).start()
        threading.Thread(target=self._alert_loop, daemon=True).start()
        self._telegram.start()

    def _hotkey_loop(self) -> None:
        if os.name != "nt":
            return
        u32 = ctypes.windll.user32
        self._hotkey_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        ok_show = bool(u32.RegisterHotKey(None, HOTKEY_SHOW_ID, MOD_ALT | MOD_NOREPEAT, VK_SPACE))
        ok_voice = False
        voice_label = ""
        for mods, label in (
            (MOD_CONTROL | MOD_NOREPEAT, "Ctrl + Espacio"),
            (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, "Ctrl + Shift + Espacio"),
        ):
            if u32.RegisterHotKey(None, HOTKEY_VOICE_ID, mods, VK_SPACE):
                ok_voice = True
                voice_label = label
                break
        self._hotkey_label = f"{voice_label} 🎤" if ok_voice else ("Alt + Espacio" if ok_show else "Espacio (HUD)")
        self._emit("hotkey_status", {"label": self._hotkey_label})
        if not ok_show and not ok_voice:
            return
        msg = wintypes.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    if msg.wParam == HOTKEY_SHOW_ID:
                        self._bring_up("hotkey_activate")
                    elif msg.wParam == HOTKEY_VOICE_ID:
                        self._bring_up("hotkey_voice")
        finally:
            if ok_show:
                u32.UnregisterHotKey(None, HOTKEY_SHOW_ID)
            if ok_voice:
                u32.UnregisterHotKey(None, HOTKEY_VOICE_ID)

    def _bring_up(self, event_name: str) -> None:
        if self._window is None:
            return
        try:
            if self._hwnd and os.name == "nt":
                ctypes.windll.user32.ShowWindow(wintypes.HWND(self._hwnd), SW_RESTORE)
            self._window.show()
            if self._compact:
                self.set_compact(False)
            if self._hwnd and os.name == "nt":
                ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(self._hwnd))
            self._emit(event_name, {})
        except Exception:
            pass

    def _alert_loop(self) -> None:
        while not self._stop_alert_event.is_set():
            try:
                fired = memory.check_due_alerts(
                    daily_review_time=str(self._settings.get("daily_review_time") or "09:00"),
                    notify=True,
                )
                for a in fired:
                    msg = f"{a['title']}. {a['summary']}"
                    self._emit("assistant_reply", {"text": msg, "badge": "ALERTA", "model": "scheduler"})
                    self._emit("log", {"text": f"🔔 {a['title']}", "kind": "warn"})
                    if telegram_bridge.is_configured():
                        telegram_bridge.send_message(f"🔔 ALEX · {a['title']}\n{a['summary']}")
                    if self._settings.get("tts_enabled", True):
                        self._speak_async(msg)
            except Exception:
                pass
            self._stop_alert_event.wait(60.0)

    def _speak_async(self, text: str) -> None:
        if not self._settings.get("tts_enabled", True) or not (text or "").strip():
            return

        def _tts() -> None:
            voice = self._active_voice()
            self._emit("tts_state", {"playing": True})
            try:
                res = synthesize_speech(text, voice_name=voice)
                if not res.get("ok"):
                    self._emit("log", {"text": f"TTS aviso: {res.get('error', '')}", "kind": "warn"})
                    return
                if os.name == "nt" and res.get("mime_type") == "audio/wav":
                    self._emit("log", {"text": f"🔊 {voice} ({res.get('model')})", "kind": "meta"})
                    winsound.PlaySound(res["wav_bytes"], winsound.SND_MEMORY)
                else:
                    b64 = base64.b64encode(res["wav_bytes"]).decode("ascii")
                    self._emit("tts_audio", {"audio_b64": b64, "mime_type": res["mime_type"]})
            finally:
                time.sleep(0.35)
                self._emit("tts_state", {"playing": False})

        threading.Thread(target=_tts, daemon=True).start()

    # -------- Dispatch helper --------
    def _dispatch_routed(self, res: dict[str, Any], user_text: str, mode: str) -> None:
        route = str(res.get("route") or "chat").lower()
        reply = str(res.get("reply") or "").strip()
        model = str(res.get("model") or "gemini")

        if route == "sleep":
            msg = reply or "Entendido, quedo en reposo. Pulsa el micrófono o Ctrl + Espacio cuando me necesites."
            self._settings["hands_free"] = False
            memory.save_settings(self._settings)
            self._record("assistant", msg, "sleep")
            self._emit("hands_free_changed", {"enabled": False})
            self._emit("assistant_reply", {"text": msg, "badge": "REPOSO", "model": model})
            self._emit("state", {"state": "idle", "label": "EN REPOSO"})
            self._speak_async(msg)
            return

        if route == "ir_tv":
            self._run_ir_command(str(res.get("cmd") or "power"))
            return

        if route == "network":
            self._run_network_scan()
            return

        if route == "screen":
            self._run_screen_vision(str(res.get("question") or user_text))
            return

        if route == "whatsapp":
            self._run_whatsapp_read()
            return

        if route == "status":
            st = system_info.get_system_status()
            text = st["summary"]
            self._record("assistant", text, "status")
            self._emit("assistant_reply", {"text": text, "badge": "ESTADO PC", "model": "win32"})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(text)
            return

        if route == "projects":
            rev = memory.review_projects()
            text = rev["summary"]
            self._record("assistant", text, "projects")
            self._emit("assistant_reply", {"text": text, "badge": "PROYECTOS", "model": "local"})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(f"Revisé {rev['count']} proyectos. Revisa el resumen en pantalla.")
            return

        if route == "remember":
            note = str(res.get("note") or user_text).strip()
            memory.add_memory(note)
            msg = reply or f"Guardado en memoria: {note}"
            self._record("assistant", msg, "memory")
            self._emit("assistant_reply", {"text": msg, "badge": "MEMORIA", "model": model})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(msg)
            return

        if route == "schedule":
            added = memory.add_task(
                title=str(res.get("title") or user_text),
                due=str(res.get("due") or "09:00"),
                recurrence=str(res.get("recurrence") or "once"),
            )
            msg = reply if added.get("ok") else str(added.get("error"))
            self._record("assistant", msg, "schedule")
            self._emit("assistant_reply", {"text": msg, "badge": "ALERTA", "model": "scheduler"})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(msg)
            return

        if route == "code":
            msg = reply or "Consultando a Antigravity..."
            self._emit("assistant_reply", {"text": msg, "badge": "ANTIGRAVITY", "model": "sdk"})
            self._emit("state", {"state": "thinking", "label": "ANTIGRAVITY..."})
            out = antigravity_bridge.run_coding_task(
                prompt=str(res.get("prompt") or user_text),
                project_dir=str(res.get("project") or ""),
                allow_write=False,
            )
            final = out.get("reply") if out.get("ok") else f"Error: {out.get('error')}"
            self._record("assistant", final, "code")
            self._emit("assistant_reply", {"text": final, "badge": "ANTIGRAVITY", "model": out.get("engine", "sdk")})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(final[:220])
            return

        if route == "action" and mode == "auto":
            task = str(res.get("task") or user_text)
            live = self._settings.get("action_mode", "live") == "live"
            self._record("assistant", reply or task, f"action:{'live' if live else 'sim'}")
            self._emit("assistant_reply", {"text": reply or f"Ejecutando: {task}", "badge": "FREEFALL", "model": model})
            if reply:
                self._speak_async(reply)
            self._start_freefall(task, live=live)
            return

        # Default chat
        self._record("assistant", reply, "chat")
        self._emit("assistant_reply", {"text": reply, "badge": "ALEX", "model": model})
        self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
        self._speak_async(reply)

    def _start_freefall(self, task: str, live: bool) -> None:
        res = self._bridge.start(task=task, live=live, max_turns=12 if live else 6)
        if not res.get("ok"):
            err = res.get("error", "No se pudo iniciar Freefall.")
            self._emit("log", {"text": err, "kind": "error"})
            self._emit("assistant_reply", {"text": err, "badge": "ERROR", "model": "freefall"})
            self._emit("state", {"state": "idle", "label": "ERROR"})

    # -------- JS API --------
    def get_init_state(self) -> dict[str, Any]:
        return {
            "has_key": get_api_key() is not None,
            "has_freefall": find_freefall_exe() is not None,
            "settings": self._settings,
            "voice_presets": VOICE_PRESETS,
            "active_voice": self._active_voice(),
            "history": self._history[-30:],
            "hotkey": self._hotkey_label,
            "running": self._bridge.is_running(),
        }

    def poll_events(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for _ in range(80):
            try:
                out.append(self._events.get_nowait())
            except queue.Empty:
                break
        return out

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if isinstance(patch, dict):
            for k in ("mode", "action_mode", "voice_gender", "voice_male", "voice_female", "tts_enabled", "stealth", "hands_free", "daily_review_time"):
                if k in patch:
                    self._settings[k] = patch[k]
            memory.save_settings(self._settings)
            if "hands_free" in patch:
                self._emit("hands_free_changed", {"enabled": bool(self._settings["hands_free"])})
            if "tts_enabled" in patch and not patch["tts_enabled"] and os.name == "nt":
                try:
                    winsound.PlaySound(None, winsound.SND_PURGE)
                except Exception:
                    pass
            if "stealth" in patch and self._hwnd:
                st = _apply_win32_style(self._hwnd, stealth=bool(self._settings["stealth"]))
                self._emit("stealth_status", {"enabled": st})
            if "voice_gender" in patch or "voice_male" in patch or "voice_female" in patch:
                v = self._active_voice()
                sample = f"Hola, soy Alex. Voz {'femenina' if self._settings['voice_gender'] == 'female' else 'masculina'} activada."
                self._emit("voice_changed", {"gender": self._settings["voice_gender"], "voice": v})
                self._speak_async(sample)
        return self._settings

    def submit_command(self, text: str) -> dict[str, Any]:
        prompt = (text or "").strip()
        if not prompt:
            return {"ok": False, "error": "Comando vacío."}
        if not get_api_key():
            return {"ok": False, "error": "Falta GEMINI_API_KEY en Windows."}
        mode = self._settings.get("mode", "auto")
        self._record("user", prompt, mode)

        def _work() -> None:
            try:
                if mode in ("dry-run", "live"):
                    self._start_freefall(prompt, live=(mode == "live"))
                    return
                if mode == "auto":
                    fast = fast_local_route(prompt)
                    if fast is not None:
                        self._dispatch_routed(fast, prompt, mode)
                        return
                self._emit("state", {"state": "thinking", "label": "ALEX PENSANDO..."})
                recent = [{"role": h["role"], "text": h["text"]} for h in self._history[-7:-1] if h.get("role") in ("user", "assistant")]
                res = route_text(
                    prompt,
                    recent_history=recent,
                    memory_notes=memory.load_memory(),
                    gender=self._settings.get("voice_gender", "male"),
                    force_chat=(mode == "chat"),
                )
                self._dispatch_routed(res, prompt, mode)
            except Exception as exc:
                self._emit("log", {"text": f"Error: {exc}", "kind": "error"})
                self._emit("assistant_reply", {"text": f"Error: {exc}", "badge": "ERROR", "model": ""})
                self._emit("state", {"state": "idle", "label": "ERROR"})

        threading.Thread(target=_work, daemon=True).start()
        return {"ok": True}

    def voice_command(self, audio_b64: str, mime_type: str = "audio/webm") -> dict[str, Any]:
        if not audio_b64 or not get_api_key():
            return {"ok": False, "error": "Audio vacío o sin GEMINI_API_KEY."}

        def _work() -> None:
            try:
                self._emit("state", {"state": "thinking", "label": "PROCESANDO VOZ..."})
                mode = self._settings.get("mode", "auto")
                recent = [{"role": h["role"], "text": h["text"]} for h in self._history[-6:] if h.get("role") in ("user", "assistant")]
                res = route_audio(
                    audio_b64,
                    mime_type=mime_type,
                    recent_history=recent,
                    memory_notes=memory.load_memory(),
                    gender=self._settings.get("voice_gender", "male"),
                    force_chat=(mode == "chat"),
                )
                if res.get("route") == "empty":
                    self._emit("log", {"text": "No se detectó voz clara.", "kind": "warn"})
                    self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
                    return
                tr = str(res.get("transcript") or "").strip()
                if tr:
                    self._emit("transcript", {"text": tr})
                    self._record("user", tr, f"voz:{mode}")
                if mode in ("dry-run", "live"):
                    if tr:
                        self._start_freefall(tr, live=(mode == "live"))
                    else:
                        self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
                    return
                self._dispatch_routed(res, tr, mode)
            except Exception as exc:
                self._emit("log", {"text": f"Error voz: {exc}", "kind": "error"})
                self._emit("state", {"state": "idle", "label": "ERROR"})

        threading.Thread(target=_work, daemon=True).start()
        return {"ok": True}

    def _run_ir_command(self, cmd: str = "power") -> None:
        self._emit("state", {"state": "thinking", "label": "BROADLINK IR..."})
        res = broadlink_ir.send_lg_command(cmd)
        msg = res.get("reply") if res.get("ok") else str(res.get("error") or "Error IR")
        badge = "TV LG · IR" if res.get("ok") else "BROADLINK"
        self._record("assistant", msg, "ir_tv")
        self._emit("assistant_reply", {"text": msg, "badge": badge, "model": res.get("device", "rm4mini")})
        self._emit("log", {"text": f"📺 {msg}", "kind": "ok" if res.get("ok") else "warn"})
        self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
        self._speak_async(msg)

    def _run_network_scan(self) -> None:
        self._emit("state", {"state": "thinking", "label": "ESCANEANDO WI-FI..."})
        self._emit("assistant_reply", {"text": "Escaneando dispositivos en tu red Wi-Fi...", "badge": "RED WI-FI", "model": "radar"})
        res = network_radar.scan_network(deep_sweep=True)
        self._record("assistant", res["summary"], "network")
        self._emit("assistant_reply", {"text": res["summary"], "badge": f"WI-FI · {res['count']}", "model": res.get("ssid") or "LAN"})
        self._emit("network_result", res)
        self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
        ssid = f" {res['ssid']}" if res.get("ssid") else ""
        self._speak_async(f"Detecté {res['count']} dispositivos conectados en tu red{ssid}. Tienes la lista en pantalla.")

    def quick_network(self) -> dict[str, Any]:
        threading.Thread(target=self._run_network_scan, daemon=True).start()
        return {"ok": True}

    def save_device_alias(self, mac_or_ip: str, alias: str) -> dict[str, Any]:
        aliases = network_radar.save_alias(mac_or_ip, alias)
        return {"ok": True, "aliases": aliases}

    def _run_screen_vision(self, question: str = "") -> None:
        self._emit("state", {"state": "thinking", "label": "VIENDO PANTALLA..."})
        self._emit("assistant_reply", {"text": "Capturando y analizando tu pantalla en vivo...", "badge": "VISIÓN", "model": "gemini-vision"})
        try:
            img_b64 = whatsapp_helper.capture_region_png_b64(None)
        except Exception as exc:
            err = f"No pude capturar tu pantalla: {exc}"
            self._emit("assistant_reply", {"text": err, "badge": "ERROR", "model": "capture"})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(err)
            return
        res = describe_screen(img_b64, question=question, gender=self._settings.get("voice_gender", "male"))
        if not res.get("ok"):
            err = f"Error analizando pantalla: {res.get('error')}"
            self._emit("assistant_reply", {"text": err, "badge": "ERROR", "model": "vision"})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(err)
            return
        reply = res.get("reply") or ""
        self._record("assistant", reply, "screen")
        self._emit("assistant_reply", {"text": reply, "badge": "VISIÓN · EN VIVO", "model": res.get("model", "vision")})
        self._emit("log", {"text": "👁 Pantalla capturada y analizada (Alex oculto por stealth).", "kind": "ok"})
        self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
        self._speak_async(reply)

    def _run_whatsapp_read(self) -> None:
        self._emit("state", {"state": "thinking", "label": "LEYENDO WHATSAPP..."})
        self._emit("assistant_reply", {"text": "Revisando tus mensajes visibles de WhatsApp...", "badge": "WHATSAPP", "model": "vision"})
        res = whatsapp_helper.read_and_suggest(focus_first=True)
        if not res.get("ok"):
            err = res.get("error", "No pude leer WhatsApp.")
            self._emit("assistant_reply", {"text": err, "badge": "WHATSAPP", "model": "error"})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
            self._speak_async(err)
            return
        summary = res.get("summary") or "Sin mensajes visibles."
        self._record("assistant", summary, "whatsapp")
        self._emit("assistant_reply", {"text": summary, "badge": f"WHATSAPP · {res.get('sender') or 'CHAT'}", "model": res.get("model", "vision")})
        self._emit("whatsapp_result", res)
        self._emit("state", {"state": "idle", "label": "EN LÍNEA"})
        speak_msg = summary
        if res.get("suggestions"):
            speak_msg += " Te dejé tres sugerencias en pantalla para responder."
        self._speak_async(speak_msg)

    def quick_whatsapp(self) -> dict[str, Any]:
        threading.Thread(target=self._run_whatsapp_read, daemon=True).start()
        return {"ok": True}

    def copy_whatsapp_reply(self, text: str) -> dict[str, Any]:
        ok = whatsapp_helper.copy_text_to_clipboard(text)
        return {"ok": ok}

    def draft_whatsapp_reply(self, text: str) -> dict[str, Any]:
        return whatsapp_helper.draft_reply_in_whatsapp(text)

    def quick_status(self) -> dict[str, Any]:
        st = system_info.get_system_status()
        self._emit("assistant_reply", {"text": st["summary"], "badge": "ESTADO PC", "model": "win32"})
        self._speak_async(st["summary"])
        return st

    def quick_projects(self) -> dict[str, Any]:
        rev = memory.review_projects()
        self._emit("assistant_reply", {"text": rev["summary"], "badge": "PROYECTOS", "model": "local"})
        self._speak_async(f"Tienes {rev['count']} proyectos registrados. Resumen en pantalla.")
        return rev

    def get_schedule(self) -> dict[str, Any]:
        return memory.load_schedule()

    def add_task_ui(self, title: str, due: str, recurrence: str = "once") -> dict[str, Any]:
        return memory.add_task(title, due, recurrence)

    def remove_task_ui(self, task_id: str) -> dict[str, Any]:
        return {"ok": memory.remove_task(task_id)}

    def get_memory_notes(self) -> list[str]:
        return memory.load_memory()

    def add_memory_note(self, note: str) -> list[str]:
        return memory.add_memory(note)

    def clear_memory_notes(self) -> list[str]:
        memory.clear_memory()
        return []

    def speak_text(self, text: str) -> None:
        self._speak_async(text)

    def confirm_action(self, allow: bool) -> dict[str, Any]:
        return self._bridge.send_confirm(bool(allow))

    def stop_action(self) -> dict[str, Any]:
        return self._bridge.stop()

    def clear_history(self) -> None:
        self._history = []
        memory.save_history([])

    def set_compact(self, compact: bool) -> dict[str, Any]:
        self._compact = bool(compact)
        if self._window is not None:
            left, top, right, bottom = _work_area()
            tw = COMPACT_W if self._compact else EXPANDED_W
            th = COMPACT_H if self._compact else EXPANDED_H
            tx = max(left + 10, right - tw - 22)
            ty = max(top + 10, bottom - th - 22)
            if self._hwnd and os.name == "nt":
                u32 = ctypes.windll.user32
                u32.ShowWindow(wintypes.HWND(self._hwnd), SW_RESTORE)
                u32.SetWindowPos(wintypes.HWND(self._hwnd), wintypes.HWND(-1), tx, ty, tw, th, SWP_SHOWWINDOW)
            else:
                self._window.resize(tw, th)
                self._window.move(tx, ty)
        self._emit("compact_changed", {"compact": self._compact})
        return {"ok": True, "compact": self._compact}

    # -------- Telegram Remote Control --------
    def _handle_telegram_text(self, text: str, chat_id: str) -> None:
        low = text.strip().lower()
        try:
            if low in ("/start", "/ayuda", "/help"):
                telegram_bridge.send_message(
                    "👋 Soy ALEX conectado a tu laptop.\n"
                    "Comandos rápidos:\n"
                    "• /status — batería, RAM, disco y ventana activa\n"
                    "• /proyectos — revisión de repos locales\n"
                    "• /pantalla — foto en vivo + análisis de Gemini Vision\n"
                    "• /whatsapp — lee tus chats visibles y sugiere respuestas\n"
                    "• /alertas — lista tus recordatorios programados\n"
                    "• /live <orden> — ejecuta acción real con Freefall\n"
                    "También puedes escribirme o mandarme notas de voz en español.",
                    chat_id,
                )
                return
            if low.startswith("/tv"):
                arg = low[3:].strip()
                cmd_map = {"": "power", "on": "power", "off": "power", "power": "power", "vol+": "vol_up", "vol-": "vol_down", "mute": "mute", "input": "input"}
                res = broadlink_ir.send_lg_command(cmd_map.get(arg, "power"))
                telegram_bridge.send_message(f"📺 {res.get('reply') or res.get('error')}", chat_id)
                return
            if low in ("/red", "/wifi"):
                res = network_radar.scan_network(deep_sweep=True)
                telegram_bridge.send_message(f"📡 {res['summary']}", chat_id)
                return
            if low == "/status":
                telegram_bridge.send_message(f"📊 {system_info.get_system_status()['summary']}", chat_id)
                return
            if low == "/proyectos":
                telegram_bridge.send_message(f"📂 Proyectos:\n{memory.review_projects()['summary']}", chat_id)
                return
            if low == "/alertas":
                tasks = memory.load_schedule().get("tasks", [])
                if not tasks:
                    telegram_bridge.send_message("🔔 No tienes alertas programadas.", chat_id)
                else:
                    lines = [f"• {t['due']} ({t['recurrence']}) — {t['title']}" for t in tasks if not t.get("done")]
                    telegram_bridge.send_message("🔔 Alertas:\n" + ("\n".join(lines) or "Sin pendientes."), chat_id)
                return
            if low == "/pantalla":
                img = whatsapp_helper.capture_region_png_b64(None)
                desc = describe_screen(img, "Describe brevemente qué está abierto en pantalla ahora.", self._settings.get("voice_gender", "male"))
                telegram_bridge.send_photo_b64(img, desc.get("reply") or "Pantalla actual", chat_id)
                return
            if low == "/whatsapp":
                res = whatsapp_helper.read_and_suggest(focus_first=True)
                if not res.get("ok"):
                    telegram_bridge.send_message(f"⚠ {res.get('error')}", chat_id)
                    return
                sugs = "\n".join(f"• {s.get('label')}: {s.get('text')}" for s in res.get("suggestions", []))
                telegram_bridge.send_message(f"💬 WhatsApp ({res.get('sender') or 'chat'}):\n{res.get('summary')}\n\n{sugs}", chat_id)
                return
            if low.startswith("/live "):
                task = text.strip()[6:].strip()
                if task:
                    res = self._bridge.start(task=task, live=True, max_turns=10)
                    telegram_bridge.send_message(
                        f"▶ Freefall LIVE iniciado: {task}" if res.get("ok") else f"⚠ {res.get('error')}",
                        chat_id,
                    )
                return

            # Smart Gemini routing for natural Spanish text
            res = route_text(text, memory_notes=memory.load_memory(), gender=self._settings.get("voice_gender", "male"))
            self._reply_telegram_route(res, text, chat_id)
        except Exception as exc:
            telegram_bridge.send_message(f"⚠ Error: {exc}", chat_id)

    def _handle_telegram_voice(self, file_id: str, chat_id: str, mime_hint: str = "") -> None:
        try:
            b64, mime = telegram_bridge.download_file_b64(file_id)
            res = route_audio(b64, mime_type=mime_hint or mime, memory_notes=memory.load_memory(), gender=self._settings.get("voice_gender", "male"))
            if res.get("route") == "empty":
                telegram_bridge.send_message("No alcancé a escuchar voz clara.", chat_id)
                return
            self._reply_telegram_route(res, str(res.get("transcript") or ""), chat_id)
        except Exception as exc:
            telegram_bridge.send_message(f"⚠ Error procesando voz: {exc}", chat_id)

    def _reply_telegram_route(self, res: dict[str, Any], user_text: str, chat_id: str) -> None:
        route = str(res.get("route") or "chat").lower()
        reply = str(res.get("reply") or "").strip()
        if route == "screen":
            img = whatsapp_helper.capture_region_png_b64(None)
            desc = describe_screen(img, str(res.get("question") or user_text), self._settings.get("voice_gender", "male"))
            telegram_bridge.send_photo_b64(img, desc.get("reply") or "Pantalla actual", chat_id)
        elif route == "whatsapp":
            wa = whatsapp_helper.read_and_suggest(focus_first=True)
            sugs = "\n".join(f"• {s.get('label')}: {s.get('text')}" for s in wa.get("suggestions", []))
            telegram_bridge.send_message(f"💬 {wa.get('summary') or wa.get('error')}\n\n{sugs}", chat_id)
        elif route == "ir_tv":
            ir = broadlink_ir.send_lg_command(str(res.get("cmd") or "power"))
            telegram_bridge.send_message(f"📺 {ir.get('reply') or ir.get('error')}", chat_id)
        elif route == "network":
            net = network_radar.scan_network(deep_sweep=True)
            telegram_bridge.send_message(f"📡 {net['summary']}", chat_id)
        elif route == "status":
            telegram_bridge.send_message(f"📊 {system_info.get_system_status()['summary']}", chat_id)
        elif route == "projects":
            telegram_bridge.send_message(f"📂 Proyectos:\n{memory.review_projects()['summary']}", chat_id)
        elif route == "remember":
            note = str(res.get("note") or user_text).strip()
            memory.add_memory(note)
            telegram_bridge.send_message(reply or f"Guardado: {note}", chat_id)
        elif route == "schedule":
            added = memory.add_task(str(res.get("title") or user_text), str(res.get("due") or "09:00"), str(res.get("recurrence") or "once"))
            telegram_bridge.send_message(reply if added.get("ok") else str(added.get("error")), chat_id)
        elif route == "code":
            out = antigravity_bridge.run_coding_task(str(res.get("prompt") or user_text), str(res.get("project") or ""), allow_write=False)
            telegram_bridge.send_message(f"🤖 Antigravity:\n{out.get('reply') or out.get('error')}", chat_id)
        elif route == "action":
            task = str(res.get("task") or user_text)
            self._bridge.start(task=task, live=False, max_turns=6)
            telegram_bridge.send_message(f"🧪 Simulación Freefall: {task}\n(Usa `/live {task}` si quieres ejecutarlo de verdad).", chat_id)
        else:
            telegram_bridge.send_message(reply or "Listo.", chat_id)

    def shutdown(self) -> None:
        self._stop_alert_event.set()
        self._telegram.stop()
        self._bridge.stop()
        if os.name == "nt" and self._hotkey_tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hotkey_tid, 0x0012, 0, 0)
            except Exception:
                pass

    def close_app(self) -> None:
        self.shutdown()
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                os._exit(0)


def main() -> None:
    api = AlexAPI()
    left, top, right, bottom = _work_area()
    window = webview.create_window(
        title=APP_TITLE,
        url=UI_PATH.as_uri(),
        js_api=api,
        width=EXPANDED_W,
        height=EXPANDED_H,
        x=max(left + 10, right - EXPANDED_W - 22),
        y=max(top + 10, bottom - EXPANDED_H - 22),
        frameless=True,
        easy_drag=False,
        on_top=True,
        resizable=False,
        background_color="#050b14",
        shadow=True,
    )
    api.attach_window(window)
    window.events.loaded += lambda: threading.Thread(target=api._setup_native, daemon=True).start()
    try:
        webview.start(gui="edgechromium", debug=False)
    finally:
        api.shutdown()


if __name__ == "__main__":
    main()
