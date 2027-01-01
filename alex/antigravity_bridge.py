"""Optional bridge to Google Antigravity Python SDK (falls back to Gemini REST)."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
from typing import Any

from alex.gemini_engine import chat_plain

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DEFAULT_BRIDGE = pathlib.Path.home() / ".gemini" / "antigravity" / "scratch" / "antigravity-bridge"


def run_coding_task(prompt: str, project_dir: str = "", allow_write: bool = False) -> dict[str, Any]:
    runner = DEFAULT_BRIDGE / "runner.py"
    py_bin = DEFAULT_BRIDGE / ".venv" / "Scripts" / "python.exe"
    if runner.exists() and py_bin.exists():
        args = [str(py_bin), str(runner), "--prompt", prompt]
        if project_dir:
            args.extend(["--project", project_dir])
        if allow_write:
            args.append("--write")
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                creationflags=CREATE_NO_WINDOW,
            )
            data = json.loads((proc.stdout or "").strip() or "{}")
            if data.get("ok"):
                return data
            if allow_write:
                return {"ok": False, "error": data.get("error") or proc.stderr or "Error Antigravity SDK"}
        except Exception as exc:
            if allow_write:
                return {"ok": False, "error": str(exc)}

    # Portable fallback if Antigravity SDK venv isn't present on another machine
    ctx = f"Proyecto: {project_dir}\nTarea: {prompt}" if project_dir else prompt
    return chat_plain(ctx, system_hint="Eres Alex, asistente de programación en español.")
