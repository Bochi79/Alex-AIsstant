"""Interactive subprocess bridge for Freefall 0.4.0 desktop automation."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

from alex.gemini_engine import get_api_key

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DEFAULT_FREEFALL_PATHS = (
    r"C:\Program Files\Freefall\bin\freefall.exe",
    shutil.which("freefall") or "",
)

CONFIRM_RE = re.compile(r"\[confirm\]\s*(.+?)\s*\[y/N\]\s*$", re.IGNORECASE | re.DOTALL)
RESULT_RE = re.compile(r"result:\s*(done|stopped|error|failed)\b.*?(?::\s*(.+)|\[(.+)\])?$", re.IGNORECASE)


def find_freefall_exe() -> str | None:
    for path in DEFAULT_FREEFALL_PATHS:
        if path and os.path.exists(path):
            return path
    return None


class FreefallBridge:
    def __init__(self, emit: Callable[[str, dict], None]) -> None:
        self._emit = emit
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._stop_requested = False

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(
        self,
        task: str,
        live: bool = False,
        max_turns: int = 10,
        provider: str = "gemini:gemini-3.5-flash-lite",
    ) -> dict:
        if self.is_running():
            return {"ok": False, "error": "Freefall ya está ejecutando una tarea."}
        exe = find_freefall_exe()
        if not exe:
            return {"ok": False, "error": "Freefall no está instalado en este equipo."}
        key = get_api_key()
        if not key:
            return {"ok": False, "error": "No se encontró GEMINI_API_KEY."}

        args = [exe, "run", "--provider", provider, "--max-turns", str(max_turns)]
        if live:
            args.extend(["--live", "--yes-live"])
        else:
            args.append("--dry-run")
        args.extend(["--text", task])

        env = os.environ.copy()
        env["GEMINI_API_KEY"] = key
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"

        self._stop_requested = False
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                bufsize=0,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        with self._lock:
            self._proc = proc

        mode_label = "LIVE" if live else "DRY-RUN"
        self._emit("state", {"state": "acting", "label": f"FREEFALL · {mode_label}"})
        self._emit("log", {"text": f"▶ [{mode_label}] {task}", "kind": "meta"})

        threading.Thread(target=self._reader_loop, args=(proc, task, live), daemon=True).start()
        return {"ok": True, "mode": mode_label}

    def send_confirm(self, allow: bool) -> dict:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return {"ok": False, "error": "No hay confirmación pendiente."}
        try:
            proc.stdin.write(b"y\n" if allow else b"n\n")
            proc.stdin.flush()
            self._emit("log", {"text": f"↳ Confirmación: {'PERMITIDO' if allow else 'CANCELADO'}", "kind": "meta"})
            self._emit("confirm_clear", {})
            self._emit("state", {"state": "acting", "label": "EJECUTANDO..."})
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop(self) -> dict:
        self._stop_requested = True
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return {"ok": True, "stopped": False}
        pid = proc.pid
        try:
            proc.terminate()
        except Exception:
            pass
        time.sleep(0.15)
        if proc.poll() is None and os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=5,
            )
        self._emit("confirm_clear", {})
        self._emit("log", {"text": "■ Freefall detenido.", "kind": "warn"})
        return {"ok": True, "stopped": True}

    def _reader_loop(self, proc: subprocess.Popen[bytes], task: str, live: bool) -> None:
        buf = ""
        final_status = "done"
        final_summary = ""
        last_confirm = ""
        try:
            stream = proc.stdout
            if stream is not None:
                while True:
                    chunk = stream.read(1)
                    if not chunk:
                        break
                    lead = chunk[0]
                    raw = chunk
                    if lead & 0x80:
                        if (lead & 0xE0) == 0xC0:
                            raw += stream.read(1)
                        elif (lead & 0xF0) == 0xE0:
                            raw += stream.read(2)
                        elif (lead & 0xF8) == 0xF0:
                            raw += stream.read(3)
                    ch = raw.decode("utf-8", errors="replace")
                    if ch == "\r":
                        continue
                    if ch == "\n":
                        line = buf.strip()
                        buf = ""
                        if line:
                            st, sm = self._handle_line(line)
                            if st:
                                final_status = st
                            if sm:
                                final_summary = sm
                        continue
                    buf += ch
                    if buf.endswith("? [y/N]") or buf.endswith("? [y/N] "):
                        m = CONFIRM_RE.search(buf)
                        if m:
                            prompt_text = m.group(1).strip()
                            if prompt_text != last_confirm:
                                last_confirm = prompt_text
                                self._emit("state", {"state": "confirm", "label": "CONFIRMAR ACCIÓN"})
                                self._emit("confirm_request", {"prompt": prompt_text})
                                self._emit("log", {"text": f"⚠ Confirmar: {prompt_text}", "kind": "warn"})
                            buf = ""
                if buf.strip():
                    st, sm = self._handle_line(buf.strip())
                    if st:
                        final_status = st
                    if sm:
                        final_summary = sm
        finally:
            code = proc.wait()
            with self._lock:
                self._proc = None
            self._emit("confirm_clear", {})
            if self._stop_requested:
                summary = "Tarea detenida."
                ok = False
            elif code == 0 and final_status == "done":
                summary = final_summary or ("Tarea completada." if live else "Simulación completada.")
                ok = True
            else:
                summary = final_summary or f"Finalizó con código {code}."
                ok = False
            self._emit("freefall_done", {"ok": ok, "summary": summary, "task": task, "live": live})
            self._emit("state", {"state": "idle", "label": "EN LÍNEA"})

    def _handle_line(self, line: str) -> tuple[str | None, str | None]:
        kind = "info"
        if "provider error" in line or "FAIL" in line or "REFUSED" in line:
            kind = "error"
        elif "interrupted:" in line or "SKIPPED" in line or "WARN" in line:
            kind = "warn"
        elif "posted:" in line or "would post:" in line or "result: done" in line:
            kind = "ok"
        elif "cmd " in line:
            kind = "cmd"
        self._emit("log", {"text": line, "kind": kind})
        m = RESULT_RE.search(line)
        if m:
            return m.group(1).lower(), (m.group(2) or m.group(3) or "").strip()
        return None, None
