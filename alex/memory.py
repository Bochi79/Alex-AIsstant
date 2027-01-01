"""Persistent local memory, conversation history, project reviewer, and scheduled alerts."""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import subprocess
import uuid
from typing import Any

DATA_DIR = pathlib.Path(__file__).resolve().parent.parent / "data"
MEMORY_PATH = DATA_DIR / "memory.json"
HISTORY_PATH = DATA_DIR / "history.json"
SCHEDULE_PATH = DATA_DIR / "schedule.json"
SETTINGS_PATH = DATA_DIR / "settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "mode": "auto",          # auto | chat | dry-run | live
    "action_mode": "live",   # live | dry-run (when mode == auto)
    "voice_gender": "male",  # male | female
    "voice_male": "Charon",
    "voice_female": "Aoede",
    "tts_enabled": True,
    "stealth": True,
    "hands_free": True,
    "daily_review_time": "09:00",
}

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _ensure_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _read_json(path: pathlib.Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write_json(path: pathlib.Path, data: Any) -> None:
    _ensure_dir()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ---- Settings ----
def load_settings() -> dict[str, Any]:
    raw = _read_json(SETTINGS_PATH, {})
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def save_settings(settings: dict[str, Any]) -> None:
    _write_json(SETTINGS_PATH, settings)


# ---- History ----
def load_history() -> list[dict[str, Any]]:
    data = _read_json(HISTORY_PATH, [])
    return data if isinstance(data, list) else []


def save_history(items: list[dict[str, Any]]) -> None:
    _write_json(HISTORY_PATH, items[-100:])


# ---- Long-term Memory ----
def load_memory() -> list[str]:
    data = _read_json(MEMORY_PATH, [])
    return data if isinstance(data, list) else []


def add_memory(note: str) -> list[str]:
    clean = note.strip()
    if not clean:
        return load_memory()
    items = load_memory()
    if clean not in items:
        items.append(clean)
        items = items[-40:]
        _write_json(MEMORY_PATH, items)
    return items


def clear_memory() -> None:
    _write_json(MEMORY_PATH, [])


# ---- Projects & Scheduled Tasks ----
def _discover_default_projects() -> list[str]:
    candidates = [
        pathlib.Path.home() / ".gemini" / "antigravity" / "scratch" / "alex-assistant",
        pathlib.Path.home() / ".gemini" / "antigravity" / "scratch" / "jarvis-freefall",
        pathlib.Path.home() / ".gemini" / "antigravity" / "scratch" / "MoneyPrinterTurbo",
    ]
    return [str(p) for p in candidates if p.is_dir()]


def load_schedule() -> dict[str, Any]:
    raw = _read_json(SCHEDULE_PATH, None)
    if isinstance(raw, dict):
        raw.setdefault("projects", [])
        raw.setdefault("tasks", [])
        raw.setdefault("last_daily_review", "")
        return raw
    store = {
        "projects": _discover_default_projects(),
        "tasks": [],
        "last_daily_review": "",
    }
    save_schedule(store)
    return store


def save_schedule(store: dict[str, Any]) -> None:
    _write_json(SCHEDULE_PATH, store)


def add_project(path: str) -> dict[str, Any]:
    clean = path.strip().strip('"')
    if not clean or not os.path.isdir(clean):
        return {"ok": False, "error": "Carpeta de proyecto no encontrada."}
    store = load_schedule()
    if clean not in store["projects"]:
        store["projects"].append(clean)
        save_schedule(store)
    return {"ok": True, "projects": store["projects"]}


def _git_summary(p: pathlib.Path) -> dict[str, Any]:
    if not (p / ".git").exists():
        return {"is_git": False}
    try:
        branch = subprocess.run(
            ["git", "-C", str(p), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=6, creationflags=CREATE_NO_WINDOW,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(p), "status", "--porcelain"],
            capture_output=True, text=True, timeout=6, creationflags=CREATE_NO_WINDOW,
        ).stdout.splitlines()
        return {"is_git": True, "branch": branch or "?", "dirty_count": len(dirty)}
    except Exception:
        return {"is_git": True, "error": "git no disponible"}


def review_projects() -> dict[str, Any]:
    store = load_schedule()
    reports: list[dict[str, Any]] = []
    lines: list[str] = []
    for raw in store.get("projects", []):
        p = pathlib.Path(raw)
        if not p.exists():
            reports.append({"name": p.name, "path": raw, "exists": False})
            lines.append(f"• {p.name}: carpeta no encontrada.")
            continue
        todos = 0
        latest_ts = 0.0
        latest_file = ""
        scanned = 0
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in (".venv", "venv", "node_modules", ".git", "__pycache__", "data")]
            for fn in files:
                fp = pathlib.Path(root) / fn
                if fp.suffix in (".py", ".js", ".ts", ".html", ".css"):
                    scanned += 1
                    try:
                        mt = fp.stat().st_mtime
                        if mt > latest_ts:
                            latest_ts = mt
                            latest_file = str(fp.relative_to(p))
                        if fp.stat().st_size < 120_000 and scanned <= 120:
                            txt = fp.read_text(encoding="utf-8", errors="ignore")
                            todos += txt.count("TODO") + txt.count("FIXME")
                    except OSError:
                        pass
            if scanned >= 200:
                break
        g = _git_summary(p)
        git_txt = f"git {g['branch']} ({g['dirty_count']} sin commit)" if g.get("is_git") and "branch" in g else "sin git"
        stamp = dt.datetime.fromtimestamp(latest_ts).strftime("%d/%m %H:%M") if latest_ts else "N/A"
        lines.append(f"• {p.name}: {git_txt}, {todos} TODO, últ. {stamp} ({latest_file})")
        reports.append({"name": p.name, "path": str(p), "exists": True, "git": g, "todos": todos, "latest": latest_file})
    return {
        "ok": True,
        "count": len(reports),
        "projects": reports,
        "summary": "\n".join(lines) or "No hay proyectos registrados.",
    }


def add_task(title: str, due: str, recurrence: str = "once", project: str = "") -> dict[str, Any]:
    title = title.strip()
    due = due.strip()
    if not title:
        return {"ok": False, "error": "Falta el título de la tarea."}
    try:
        if len(due) == 5 and ":" in due:
            hh, mm = map(int, due.split(":"))
            now = dt.datetime.now()
            target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if target <= now and recurrence == "daily":
                target += dt.timedelta(days=1)
            due_str = target.strftime("%Y-%m-%d %H:%M")
        else:
            dt.datetime.strptime(due, "%Y-%m-%d %H:%M")
            due_str = due
    except ValueError:
        return {"ok": False, "error": "Usa formato 'HH:MM' o 'YYYY-MM-DD HH:MM'."}
    store = load_schedule()
    task = {
        "id": uuid.uuid4().hex[:8],
        "title": title,
        "due": due_str,
        "recurrence": "daily" if recurrence == "daily" else "once",
        "project": project.strip(),
        "done": False,
        "last_fired": "",
    }
    store["tasks"].append(task)
    save_schedule(store)
    return {"ok": True, "task": task}


def complete_task(task_id: str) -> bool:
    store = load_schedule()
    found = False
    for t in store["tasks"]:
        if t.get("id") == task_id:
            t["done"] = True
            found = True
    if found:
        save_schedule(store)
    return found


def remove_task(task_id: str) -> bool:
    store = load_schedule()
    before = len(store["tasks"])
    store["tasks"] = [t for t in store["tasks"] if t.get("id") != task_id]
    if len(store["tasks"]) < before:
        save_schedule(store)
        return True
    return False


def send_windows_toast(title: str, message: str) -> bool:
    if os.name != "nt":
        return False
    safe_t = title.replace("'", "''").replace("<", "").replace(">", "")[:90]
    safe_m = message.replace("'", "''").replace("<", "").replace(">", "")[:240]
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{safe_t}</text><text>{safe_m}</text></binding></visual></toast>');"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show($toast)"
    )
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
        return True
    except Exception:
        return False


def check_due_alerts(daily_review_time: str = "09:00", notify: bool = True) -> list[dict[str, Any]]:
    store = load_schedule()
    now = dt.datetime.now()
    today = now.strftime("%Y-%m-%d")
    fired: list[dict[str, Any]] = []
    dirty = False

    for t in store.get("tasks", []):
        if t.get("done"):
            continue
        try:
            due_dt = dt.datetime.strptime(str(t.get("due") or ""), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if t.get("recurrence") == "daily":
            target = now.replace(hour=due_dt.hour, minute=due_dt.minute, second=0, microsecond=0)
            if now >= target and t.get("last_fired") != today:
                t["last_fired"] = today
                dirty = True
                fired.append({"title": t["title"], "summary": f"Tarea diaria: {t['title']}"})
        else:
            if now >= due_dt and not t.get("last_fired"):
                t["last_fired"] = now.strftime("%Y-%m-%d %H:%M")
                dirty = True
                fired.append({"title": t["title"], "summary": f"Recordatorio: {t['title']}"})

    try:
        rh, rm = map(int, daily_review_time.split(":"))
        review_dt = now.replace(hour=rh, minute=rm, second=0, microsecond=0)
        if now >= review_dt and store.get("last_daily_review") != today:
            store["last_daily_review"] = today
            dirty = True
            rev = review_projects()
            fired.append({"title": "Revisión diaria de proyectos", "summary": rev["summary"]})
    except ValueError:
        pass

    if dirty:
        save_schedule(store)

    if notify:
        for alert in fired:
            send_windows_toast(f"ALEX · {alert['title']}", alert["summary"])
    return fired
