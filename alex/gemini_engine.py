"""Zero-dependency Gemini REST engine for Alex (smart router + STT + dual-gender TTS)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import struct
import threading
import urllib.error
from typing import Any

API_HOST = "generativelanguage.googleapis.com"
API_PATH_PREFIX = "/v1beta/models"

# Benchmarked fastest live models on this account (removed dead 404 gemini-2.5-* models!)
TEXT_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
)

TTS_MODELS = (
    "gemini-3.8-flash-lite-tts",
    "gemini-3.1-flash-tts-preview",
)

_tls = threading.local()
_tts_cache: dict[tuple[str, str], dict[str, Any]] = {}
_tts_cache_lock = threading.Lock()

VOICE_PRESETS = {
    "male": ("Charon", "Orus", "Puck"),
    "female": ("Aoede", "Kore"),
}


def get_api_key() -> str | None:
    """Read GEMINI_API_KEY (or GOOGLE_API_KEY) from env or HKCU\\Environment."""
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(name)
        if val and val.strip():
            return val.strip()
    if os.name == "nt":
        import winreg

        for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
                    val, _ = winreg.QueryValueEx(reg, name)
                    if val and str(val).strip():
                        return str(val).strip()
            except OSError:
                continue
    return None


def _get_conn(timeout: float = 20.0) -> http.client.HTTPSConnection:
    conn = getattr(_tls, "conn", None)
    if conn is None:
        conn = http.client.HTTPSConnection(API_HOST, timeout=timeout)
        _tls.conn = conn
    else:
        conn.timeout = timeout
    return conn


def _reset_conn() -> None:
    conn = getattr(_tls, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _tls.conn = None


def _post_json(model: str, payload: dict[str, Any], timeout: float = 18.0) -> dict[str, Any]:
    key = get_api_key()
    if not key:
        raise RuntimeError("No se encontró GEMINI_API_KEY en las variables de usuario de Windows.")
    path = f"{API_PATH_PREFIX}/{model}:generateContent"
    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": key,
        "Connection": "keep-alive",
    }
    for attempt in range(2):
        conn = _get_conn(timeout=timeout)
        try:
            conn.request("POST", path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                body = raw.decode("utf-8", errors="replace")[:240]
                raise RuntimeError(f"HTTP {resp.status} ({model}): {body or resp.reason}")
            return json.loads(raw.decode("utf-8"))
        except (http.client.HTTPException, ConnectionError, OSError):
            _reset_conn()
            if attempt == 0:
                continue
            raise
    raise RuntimeError(f"No se pudo conectar con {model}.")


def fast_local_route(text: str) -> dict[str, Any] | None:
    """Zero-latency local match for frequent obvious commands (skips Gemini HTTP call!)."""
    low = re.sub(r"[^\w\sáéíóúñ]", "", (text or "").lower()).strip()
    if not low or len(low) > 60:
        return None
    if re.search(r"\b(apagate|apágate|duerme|descansa|deja de escuchar|silencio|pausa el microfono|adios alex|adiós alex)\b", low):
        return {"route": "sleep", "reply": "Entendido, quedo en reposo.", "model": "local-fast"}
    if re.search(r"\b(bateria|batería|ram|memoria ram|disco|estado del pc|estado del sistema|status report)\b", low):
        return {"route": "status", "reply": "", "model": "local-fast"}
    if re.search(r"\b(revisa mis proyectos|estado de proyectos|mis proyectos|revisar proyectos)\b", low):
        return {"route": "projects", "reply": "", "model": "local-fast"}
    if re.search(r"\b(lee mi whatsapp|revisa mi whatsapp|mensajes de whatsapp|que tengo en whatsapp|qué tengo en whatsapp)\b", low):
        return {"route": "whatsapp", "reply": "Revisando tu WhatsApp.", "model": "local-fast"}
    if re.search(r"\b(dispositivos.*red|dispositivos.*wifi|quien esta.*wifi|quién está.*wifi|escanea.*red|radar wifi|mi red wifi|conectados.*wifi)\b", low):
        return {"route": "network", "reply": "Escaneando tu red Wi-Fi.", "model": "local-fast"}
    if re.search(r"\b(enciende|prende|apaga|prender|encender|apagar)\b.*\b(tv|tele|televisor|lg)\b", low):
        return {"route": "ir_tv", "cmd": "power", "reply": "Enviando señal al televisor LG.", "model": "local-fast"}
    if re.search(r"\b(sube|subir|mas|más)\b.*\b(volumen)\b.*\b(tv|tele|televisor|lg)\b", low):
        return {"route": "ir_tv", "cmd": "vol_up", "reply": "Subiendo el volumen del LG.", "model": "local-fast"}
    if re.search(r"\b(baja|bajar|menos)\b.*\b(volumen)\b.*\b(tv|tele|televisor|lg)\b", low):
        return {"route": "ir_tv", "cmd": "vol_down", "reply": "Bajando el volumen del LG.", "model": "local-fast"}
    if re.search(r"\b(silencia|mute|mutear)\b.*\b(tv|tele|televisor|lg)\b", low):
        return {"route": "ir_tv", "cmd": "mute", "reply": "Silenciando el televisor LG.", "model": "local-fast"}
    return None


def _extract_text(resp: dict[str, Any]) -> str:
    for cand in resp.get("candidates") or []:
        parts = (cand.get("content") or {}).get("parts") or []
        txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")).strip()
        if txt:
            return txt
    return ""


def _call_with_fallback(models: tuple[str, ...], payload: dict[str, Any], timeout: float = 24.0) -> tuple[str, dict[str, Any]]:
    last_err: Exception | None = None
    for model in models:
        try:
            return model, _post_json(model, payload, timeout=timeout)
        except Exception as exc:
            last_err = exc
            if any(code in str(exc) for code in ("HTTP 503", "HTTP 429", "HTTP 404", "HTTP 500")):
                continue
            raise
    raise RuntimeError(str(last_err or "Ningún modelo Gemini respondió."))


def _parse_json(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return {}


def _router_prompt(memory_notes: list[str] | None = None, gender: str = "male") -> str:
    tone = "cercano, sereno y preciso" if gender == "male" else "cálido, claro y ágil"
    mem_block = ""
    if memory_notes:
        mem_block = "\nMemoria del usuario:\n" + "\n".join(f"- {n}" for n in memory_notes[-10:]) + "\n"
    return (
        f"Eres ALEX, un asistente táctico personal para Windows 11 ({tone}). "
        "SÍ tienes capacidad REAL de ver la pantalla de Windows (captura en vivo + Gemini Vision) "
        "y de controlar el ratón/teclado usando Freefall 0.4.0. "
        "NUNCA digas que no puedes ver la pantalla ni controlar el equipo. "
        "Hablas siempre en español natural, breve y directo (1-2 frases salvo que pidan detalle)."
        f"{mem_block}\n"
        "Clasifica la petición del usuario y responde ÚNICAMENTE en JSON válido con una de estas rutas:\n"
        '- {"route":"screen","question":"<lo que quiere ver o analizar en pantalla>","reply":"<frase breve, ej: Déjame ver tu pantalla.>"} (si pregunta si puedes ver la pantalla, qué ves, qué hay abierto, leer un error o describir la ventana actual)\n'
        '- {"route":"action","task":"<orden clara para Freefall>","reply":"<confirmación breve, ej: Enseguida uso Freefall para...>"} (abrir apps, hacer clic, escribir en una app, navegar, mover ventanas, cerrar programas, usar Freefall)\n'
        '- {"route":"whatsapp","reply":"<frase breve, ej: Revisando tu WhatsApp.>"} (leer mensajes de WhatsApp, ver chats no leídos o sugerir cómo contestar)\n'
        '- {"route":"code","prompt":"<tarea técnica>","project":"<ruta si la indicó o vacío>","reply":"<confirmación breve>"} (revisar/explicar/editar código con Antigravity)\n'
        '- {"route":"projects","reply":"<frase breve>"} (revisar estado de proyectos locales)\n'
        '- {"route":"status","reply":"<frase breve>"} (reporte de estado del sistema: batería, RAM, disco, hora)\n'
        '- {"route":"network","reply":"<frase breve, ej: Escaneando tu red Wi-Fi.>"} (ver/listar/conocer los dispositivos conectados a la red Wi-Fi o LAN)\n'
        '- {"route":"ir_tv","cmd":"power|vol_up|vol_down|mute|ch_up|ch_down|input","reply":"<frase breve>"} (encender/apagar/volumen/silenciar/cambiar canal del televisor LG vía BroadLink)\n'
        '- {"route":"schedule","title":"<título>","due":"<HH:MM o YYYY-MM-DD HH:MM>","recurrence":"once|daily","reply":"<confirmación breve>"} (programar recordatorio o alerta)\n'
        '- {"route":"remember","note":"<dato a recordar>","reply":"<confirmación breve>"} (guardar algo en memoria persistente)\n'
        '- {"route":"sleep","reply":"<despedida breve, ej: Entendido, quedo en reposo.>"} (cuando el usuario dice apágate, duerme, descansa, silencio, deja de escuchar, pausa el micrófono, adiós Alex)\n'
        '- {"route":"chat","reply":"<respuesta breve>"} (preguntas generales, saludos, ideas, redacción)\n'
        "Para audio, incluye siempre la clave \"transcript\" con lo que dijo el usuario. "
        "Si no hay voz clara en el audio, devuelve {\"route\":\"empty\",\"transcript\":\"\",\"reply\":\"\"}."
    )


def route_text(
    text: str,
    recent_history: list[dict[str, str]] | None = None,
    memory_notes: list[str] | None = None,
    gender: str = "male",
    force_chat: bool = False,
) -> dict[str, Any]:
    contents: list[dict[str, Any]] = []
    if recent_history:
        for h in recent_history[-6:]:
            role = "user" if h.get("role") == "user" else "model"
            t = (h.get("text") or "").strip()
            if t:
                contents.append({"role": role, "parts": [{"text": t}]})
    contents.append({"role": "user", "parts": [{"text": text}]})

    if force_chat:
        payload = {
            "systemInstruction": {"parts": [{"text": f"Eres ALEX ({'masculino' if gender == 'male' else 'femenino'}), asistente personal en Windows 11 conectado a Freefall y Gemini Vision (SÍ ves la pantalla y controlas Windows en modo Auto/Live). Responde breve y natural en español."}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.55, "maxOutputTokens": 450},
        }
        model, resp = _call_with_fallback(TEXT_MODELS, payload, timeout=7.0)
        return {"route": "chat", "reply": _extract_text(resp) or "Sin respuesta.", "model": model}

    payload = {
        "systemInstruction": {"parts": [{"text": _router_prompt(memory_notes, gender)}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 320,
            "responseMimeType": "application/json",
        },
    }
    model, resp = _call_with_fallback(TEXT_MODELS, payload, timeout=7.5)
    raw = _extract_text(resp)
    parsed = _parse_json(raw)
    if not parsed:
        return {"route": "chat", "reply": raw or "No entendí la respuesta.", "model": model}
    parsed.setdefault("route", "chat")
    parsed["model"] = model
    return parsed


def route_audio(
    audio_b64: str,
    mime_type: str = "audio/webm",
    recent_history: list[dict[str, str]] | None = None,
    memory_notes: list[str] | None = None,
    gender: str = "male",
    force_chat: bool = False,
) -> dict[str, Any]:
    clean_mime = mime_type.split(";", 1)[0].strip() or "audio/webm"
    contents: list[dict[str, Any]] = []
    if recent_history:
        for h in recent_history[-4:]:
            role = "user" if h.get("role") == "user" else "model"
            t = (h.get("text") or "").strip()
            if t:
                contents.append({"role": role, "parts": [{"text": t}]})
    hint = "Escucha el audio en español y responde en JSON con route='chat', transcript y reply." if force_chat else "Escucha el audio en español, transcríbelo en 'transcript' y clasifica la orden en JSON."
    contents.append({
        "role": "user",
        "parts": [
            {"text": hint},
            {"inlineData": {"mimeType": clean_mime, "data": audio_b64}},
        ],
    })
    payload = {
        "systemInstruction": {"parts": [{"text": _router_prompt(memory_notes, gender)}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 320,
            "responseMimeType": "application/json",
        },
    }
    model, resp = _call_with_fallback(TEXT_MODELS, payload, timeout=10.0)
    raw = _extract_text(resp)
    parsed = _parse_json(raw)
    if not parsed:
        return {"route": "chat", "transcript": "", "reply": raw, "model": model}
    parsed.setdefault("route", "chat")
    parsed.setdefault("transcript", "")
    parsed["model"] = model
    return parsed


def describe_screen(img_b64: str, question: str = "", gender: str = "male") -> dict[str, Any]:
    """Analyze a live Windows screenshot using Gemini Vision."""
    q = (question or "").strip() or "Describe de forma clara y breve qué está visible en mi pantalla ahora mismo."
    tone = "sereno y preciso" if gender == "male" else "cálido y claro"
    payload = {
        "systemInstruction": {
            "parts": [{
                "text": (
                    f"Eres ALEX ({tone}), asistente personal en Windows 11 viendo la pantalla real del usuario en vivo. "
                    "Responde en español natural, directo y breve (2-4 frases) ideal para leer en voz alta. "
                    "Describe exactamente las aplicaciones, ventanas, texto o errores que realmente ves."
                )
            }]
        },
        "contents": [{
            "role": "user",
            "parts": [
                {"text": q},
                {"inlineData": {"mimeType": "image/png", "data": img_b64}},
            ],
        }],
        "generationConfig": {"temperature": 0.25, "maxOutputTokens": 420},
    }
    try:
        model, resp = _call_with_fallback(TEXT_MODELS, payload, timeout=26.0)
        return {"ok": True, "model": model, "reply": _extract_text(resp) or "Veo tu pantalla pero no pude resumirla."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def chat_plain(prompt: str, system_hint: str = "Eres Alex en español.") -> dict[str, Any]:
    payload = {
        "systemInstruction": {"parts": [{"text": system_hint}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 500},
    }
    try:
        model, resp = _call_with_fallback(TEXT_MODELS, payload, timeout=10.0)
        return {"ok": True, "engine": model, "reply": _extract_text(resp)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    bits = 16
    byte_rate = sample_rate * channels * (bits // 8)
    block_align = channels * (bits // 8)
    data_size = len(pcm_bytes)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate, byte_rate, block_align, bits,
        b"data", data_size,
    )
    return header + pcm_bytes


def synthesize_speech(text: str, voice_name: str = "Charon") -> dict[str, Any]:
    short = text.strip()[:420]
    if not short:
        return {"ok": False, "error": "empty"}
    cache_key = (voice_name, short.lower())
    if len(short) <= 70:
        with _tts_cache_lock:
            hit = _tts_cache.get(cache_key)
            if hit:
                return dict(hit, cached=True)
    payload = {
        "contents": [{"parts": [{"text": short}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_name}}},
        },
    }
    last_err = ""
    for model in TTS_MODELS:
        try:
            resp = _post_json(model, payload, timeout=14.0)
            cands = resp.get("candidates") or []
            if not cands:
                continue
            for part in (cands[0].get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") if isinstance(part, dict) else None
                if not inline or not inline.get("data"):
                    continue
                mime = str(inline.get("mimeType") or "")
                raw = base64.b64decode(inline["data"])
                if "wav" in mime.lower() or "mp3" in mime.lower() or "mpeg" in mime.lower():
                    out = {"ok": True, "wav_bytes": raw, "mime_type": mime, "model": model, "voice": voice_name}
                else:
                    m = re.search(r"rate=(\d+)", mime)
                    sr = int(m.group(1)) if m else 24000
                    wav = _pcm16_to_wav(raw, sample_rate=sr, channels=1)
                    out = {"ok": True, "wav_bytes": wav, "mime_type": "audio/wav", "model": model, "voice": voice_name}
                if len(short) <= 70:
                    with _tts_cache_lock:
                        if len(_tts_cache) > 40:
                            _tts_cache.clear()
                        _tts_cache[cache_key] = out
                return out
        except Exception as exc:
            last_err = str(exc)
            continue
    return {"ok": False, "error": last_err or "TTS sin audio"}
