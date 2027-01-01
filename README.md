# A.L.E.X. — Asistente de Escritorio para Windows 11

**Alex** reúne lo mejor de:
- **HUD holográfico flotante** (estilo líquido-cristal): *Always-on-Top*, modo compacto en orbe, **máscara animada tipo show de drones** que cambia de color y protección **stealth** (`SetWindowDisplayAffinity`) para que **tú lo veas pero Freefall no**.
- **Voz dual en español (masculina o femenina):** botón **`♂ / ♀`** integrado con voces nativas de **Google Gemini TTS** (`gemini-3.8-flash-lite-tts`):
  - Masculina: `Charon` (alternativas `Orus`, `Puck`)
  - Femenina: `Aoede` (alternativa `Kore`, con pestañas animadas en la máscara)
- **Escucha continua manos libres (`AUTO ON`):** detecta voz automáticamente y se envía tras `0.75 s` de silencio. Di *«apágate»* / *«duerme»* para ponerlo en reposo.
- **Control visual de Windows 11 con [Freefall](https://github.com/walidboulanouar/freefall)** (`0.4.0`), visión en vivo de pantalla (`Gemini Vision`), botones **Permitir (Y) / Cancelar (N)** y parada **`Esc ×2`**.
- **Lector de WhatsApp Desktop:** resume los mensajes visibles y genera 3 sugerencias de respuesta (*Copiar* / *Escribir sin enviar*).
- **Radar Wi-Fi / LAN + Control IR BroadLink:** lista los dispositivos de tu red local con alias personalizados y controla televisores LG vía **BroadLink RM4 Mini** (`python-broadlink`).
- **Bot de Telegram bidireccional:** alertas remotas y control por texto/voz (`/status`, `/proyectos`, `/pantalla`, `/whatsapp`, `/red`, `/tv`, `/alertas`, `/live`).
- **Agente de código y revisión diaria con Google Antigravity SDK** (`google-antigravity`), memoria persistente y **alertas programadas** (voz + Toast nativo de Windows 11 + Telegram).

## Requisitos
- Windows 11 con Microsoft Edge WebView2 Runtime (incluido en Windows 11).
- Python 3.10+.
- Variable de entorno de usuario **`GEMINI_API_KEY`** (nunca guardes tu clave dentro del código ni del repo).
- *(Opcional)* [Freefall `0.4.0`](https://github.com/walidboulanouar/freefall/releases) para control visual del PC.
- *(Opcional)* `google-antigravity` SDK en un `.venv` dedicado para tareas de código.
- *(Opcional)* `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en tus variables de usuario para control remoto.

## Instalación rápida
```powershell
git clone https://github.com/Bochi79/Alex-AIsstant.git
cd Alex-AIsstant
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Configura tu clave de Google AI Studio (sin imprimirla en pantalla):
```powershell
$sec = Read-Host "GEMINI_API_KEY" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
[Environment]::SetEnvironmentVariable("GEMINI_API_KEY", [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr), "User")
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
```

Inicia **Alex**:
```powershell
.\Iniciar Alex.cmd
```

## Atajos
| Atajo | Acción |
|---|---|
| **`Ctrl + Espacio`** (global) | Trae a Alex al frente y activa la escucha de voz al instante (auto-envío tras 1.35 s de silencio) |
| **`Alt + Espacio`** (global) | Muestra/expande a Alex y enfoca la caja de texto |
| **`Espacio`** (dentro del HUD) | Activa/detiene el micrófono cuando no estás escribiendo |
| **`Esc ×2`** | Parada de emergencia de Freefall |

## Estructura
```text
Alex-AIsstant/
├── app.py                     # Ventana pywebview, Win32 stealth, hotkeys, alertas y Telegram
├── alex/
│   ├── gemini_engine.py       # Keep-Alive HTTPS, enrutador rápido, STT, visión y TTS dual
│   ├── freefall_bridge.py     # Puente interactivo a Freefall con confirmaciones [y/N]
│   ├── antigravity_bridge.py  # Puente opcional al SDK google-antigravity
│   ├── whatsapp_helper.py     # Lectura visual de WhatsApp Desktop + sugerencias sin auto-envío
│   ├── network_radar.py       # Descubrimiento de dispositivos Wi-Fi / LAN con alias locales
│   ├── broadlink_ir.py        # Control IR local para TV LG vía BroadLink RM4 Mini
│   ├── telegram_bridge.py     # Bot de Telegram bidireccional + envío de capturas y alertas
│   ├── memory.py              # Memoria persistente, historial, proyectos y alertas Toast
│   └── system_info.py         # Estado del sistema (batería, RAM, disco, ventana activa)
├── ui/                        # HUD líquido-cristal con máscara de drones interactiva a 60 FPS
├── requirements.txt
└── Iniciar Alex.cmd
```

## Seguridad
- `data/`, `*.json` locales y `.env` están excluidos en `.gitignore`.
- La clave `GEMINI_API_KEY` se lee únicamente desde las variables de entorno del sistema.
