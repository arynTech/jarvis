# Jarvis

Un asistente de voz para **Mac y Windows** que hace cosas en tu ordenador: abre apps, maneja Chrome, escribe y lee
archivos, pone música, programa recordatorios, mira la pantalla cuando hace falta y te contesta hablando.

Tú eliges **el cerebro** (Claude, ChatGPT, Gemini, modelos locales con Ollama u otros) y **la voz**. Sin configurar
nada habla con una voz neuronal gratuita, y con Ollama puede funcionar entero sin pagar nada y sin cuentas.

- Se le habla con un atajo de teclado (Ctrl + Option en el Mac, Ctrl + Alt en Windows), con el botón de la ventana o diciendo su nombre.
- Pide permiso antes de hacer algo grave (borrar, enviar, instalar, comandos de administrador).
- Todo lo tuyo se queda en tu ordenador: las claves van al Llavero de macOS o al Administrador de credenciales de
  Windows, y los chats y la memoria, a la carpeta `~/.jarvis`.

> Estado: funciona a diario en macOS. La versión de Windows y la app del iPhone son más recientes; mira el
> apartado [Limitaciones](#limitaciones).

## Instalación

### macOS (Intel o Apple Silicon)

```bash
git clone <URL-de-este-repositorio> jarvis
```

```bash
cd jarvis && zsh install.sh
```

También vale un doble clic en `Instalar.command`. El instalador descarga `uv` y Python 3.11 si no los tienes, crea
el entorno `.venv`, instala las dependencias y, si tienes las herramientas de Xcode (`xcode-select --install`),
compila el reconocimiento de voz rápido y deja **Jarvis.app** en el Escritorio.

Ábrelo con Jarvis.app o con un doble clic en `Jarvis.command`. macOS pedirá permisos de micrófono, grabación de
pantalla, accesibilidad y automatización: son los que usa para oírte y manejar el ordenador.

### Windows 10 y 11

1. Descarga o clona el repositorio.
2. Doble clic en `Instalar.bat`. Instala `uv`, Python 3.11 y las dependencias, y deja un acceso directo «Jarvis» en
   el Escritorio.
3. Abre Jarvis con ese acceso directo (o con `Jarvis.bat` para ver el registro en pantalla).

Hace falta WebView2 Runtime (Windows 11 lo trae; el instalador avisa si falta).

Para repartir una carpeta portable que no necesita instalar nada, desde un Mac:
`zsh construccion/construir.sh` (necesita `brew install mingw-w64`).

## Primera vez: elegir cerebro y voz

Al abrirlo sin configurar sale la ventana **Configuración** (después está en la barra lateral, y también con
`.venv/bin/jarvis-config`). Ahí eliges el proveedor, pegas tu clave o inicias sesión, pulsas «Guardar y probar» y
listo. Las claves que pegas ahí se guardan en el Llavero / Administrador de credenciales, no en un archivo.

Quien prefiera archivos puede usar `.env` (copia de [`.env.example`](.env.example), con todas las opciones
comentadas).

### Proveedores de IA

| Proveedor (`JARVIS_PROVIDER`) | Cómo se entra | Notas |
|---|---|---|
| `claude-code` · Claude con Claude Code | Clave de API de Anthropic, o tu propio Claude Code ya iniciado | El más completo: equipo de agentes, conectores MCP. Necesita [Claude Code](https://claude.com/claude-code) instalado |
| `anthropic` · Claude por API | Clave de API | |
| `codex` · ChatGPT con tu cuenta | **Inicio de sesión** con ChatGPT | Usa Codex, el programa oficial de OpenAI (`npm install -g @openai/codex`) |
| `openai` · OpenAI por API | Clave de API | |
| `gemini` · Google Gemini | Clave de API | Tiene nivel gratuito (aistudio.google.com) |
| `openrouter`, `groq`, `mistral`, `deepseek`, `xai` | Clave de API | Por la API compatible con OpenAI de cada uno |
| `ollama` · modelos locales | Nada | Gratis y sin cuenta; elige un modelo que admita herramientas |
| `compatible` · cualquier otra | URL + clave | LM Studio, vLLM, un proxy propio… |

#### Suscripción o clave de API: qué permite cada proveedor

- **ChatGPT (Plus, Pro, Business…)**: sí se puede usar la suscripción. OpenAI permite «Sign in with ChatGPT» a
  través de Codex, su programa oficial, y Jarvis lo arranca tal cual, sin modificar. El inicio de sesión lo hace
  Codex en tu navegador; Jarvis nunca ve tu contraseña.
- **Claude (Pro, Max)**: Anthropic **no permite** que aplicaciones de terceros ofrezcan el inicio de sesión de
  claude.ai. Por eso Jarvis solo pide **clave de API**. Si ya usas Claude Code con tu cuenta en este ordenador,
  Jarvis puede usar ese Claude Code tal como está (es el programa oficial, con tu sesión), pero no gestiona ese
  inicio de sesión ni toca tus credenciales.
- **Gemini (Google AI Pro/Ultra)**: Google solo permite el inicio de sesión con suscripción dentro de sus propios
  programas. Jarvis lo ofrece con **clave de API**.
- **GitHub Copilot y otros**: no implementados.

Si vas a redistribuir o vender algo basado en esto, revisa tú mismo las condiciones vigentes de cada proveedor:
cambian, y las de uso con suscripción suelen estar pensadas para uso personal.

### Voz

| Motor (`JARVIS_TTS`) | Coste | Notas |
|---|---|---|
| `edge` (por defecto) | Gratis, sin cuenta | Voces neuronales en línea de Microsoft Edge. Necesita internet |
| `elevenlabs` | De pago | Con tu clave de ElevenLabs. La más natural |
| `openai` | De pago | Con tu clave de OpenAI |
| `kokoro`, `piper` | Gratis | Neuronales y locales, sin internet (solo macOS; `install.sh` las descarga si las eliges) |
| `say` | Gratis | La voz del sistema. También es el respaldo automático si no hay internet |

Con `JARVIS_TTS=auto` (lo normal) usa la gratuita, y pasa a ElevenLabs solo si has puesto su clave.

Para entenderte usa **Whisper en local** (gratis, sin internet; el modelo se descarga la primera vez). En macOS,
además, el reconocimiento de voz de Apple para las órdenes cortas. Con clave de ElevenLabs puede usar su dictado en
streaming.

## Qué sabe hacer

- **Ordenador**: abrir apps y archivos, clics y teclado, capturas, portapapeles, comandos de terminal (con permiso).
- **Chrome**: navegar, leer, rellenar formularios y subir archivos, en segundo plano. Con la extensión de
  [`extension/`](extension/LEEME.txt) usa tu Chrome de siempre con tus sesiones.
- **Música**: Apple Music en el Mac, YouTube en Windows; Spotify si lo enlazas.
- **Agenda y avisos**: Calendario y Recordatorios del Mac, recordatorios y tareas programadas propias.
- **Memoria**: recuerda lo que le pides entre conversaciones, proyectos con sus documentos, y aprende de tus
  correcciones.
- **WhatsApp de escritorio** (Mac), **Telegram** (hablarle desde el móvil), buscar en la web, descargar vídeos.
- **Equipo de agentes** en paralelo (con `claude-code`).

Extras opcionales:

- **Telegram**: crea un bot con @BotFather, pon `TELEGRAM_BOT_TOKEN` y vincúlalo con
  `.venv/bin/jarvis-telegram --vincular`.
- **Web móvil privada** (avisos y estado en el iPhone, por Tailscale): [`docs/WEB-MOVIL.md`](docs/WEB-MOVIL.md).
- **App del iPhone** ([`iphone/JarvisMando`](iphone/JarvisMando)): proyecto de Xcode. Pon tu equipo de
  desarrollador y tu propio identificador (el de ejemplo es `com.example.jarvismando`). Para los avisos push,
  rellena `JARVIS_APNS_*` con tu cuenta de Apple.
- **Modo escucha** ([`micro-remoto/`](micro-remoto/README.md)): oír el micro del Mac desde el móvil y avisos por
  Telegram.

## Configuración

Por orden de prioridad:

1. `~/.jarvis/ajustes.env`: lo que guarda la ventana de configuración (proveedor, modelo, voz, tu nombre).
2. `.env` en la carpeta del proyecto: opcional. Todas las variables están explicadas en
   [`.env.example`](.env.example).
3. Las claves: Llavero de macOS / Administrador de credenciales de Windows (servicio `jarvis-<proveedor>-api-key`)
   y, si no, la variable de entorno de cada proveedor (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`…).

Opciones de seguridad que conviene conocer:

| Variable | Por defecto | Qué hace |
|---|---|---|
| `JARVIS_AUTO_APPROVE` | `0` | Con `1` no pregunta nunca. No lo actives si no sabes lo que haces |
| `JARVIS_AUTONOMO` | `1` | Hace las tareas seguidas y solo pregunta lo grave |
| `JARVIS_ALLOWED_DIRS` | tu carpeta de usuario | Dónde puede leer y escribir |
| `JARVIS_HANDSFREE` | `0` | Con `1` escucha siempre y se activa al oír su nombre |

## Privacidad

- No hay servidores propios ni telemetría. Jarvis solo habla con el proveedor de IA y de voz que tú elijas (y con
  las webs que le pidas abrir).
- Lo que dices y lo que ve en pantalla se envía a ese proveedor para poder responder: aplica su política de
  privacidad, no la de este proyecto. Con Ollama y Whisper todo se queda en tu equipo, salvo la voz gratuita en
  línea (usa `JARVIS_TTS=say`, `kokoro` o `piper` si quieres que nada salga).
- Las capturas de pantalla se borran solas a las 12 horas. Los chats y la memoria están en `~/.jarvis`; bórrala
  para empezar de cero.
- `.env` y todo lo que contiene claves está en `.gitignore`. No subas nunca tu `.env`.

## Desarrollo

```bash
.venv/bin/jarvis-ui            # la app
.venv/bin/jarvis               # versión de terminal
.venv/bin/jarvis-config        # solo la ventana de configuración
.venv/bin/python pruebas/probar_movil.py        # pruebas que no gastan nada
.venv/bin/python pruebas/probar_ubicaciones.py
```

Estructura: `jarvis/` (el asistente: `backend.py` elige el proveedor, `agent*.py` son los cerebros, `tools.py` las
herramientas, `voice.py` oído y voz, `guard.py` los permisos, `ui/` la ventana), `oido/` y `lanzador/` (ayudantes
nativos de macOS), `herramientas/` y `construccion/` (Windows), `extension/` (Chrome), `iphone/` (app de iOS),
`micro-remoto/` (modo escucha), `pruebas/`.

Añadir otro proveedor compatible con OpenAI es una línea en `PROVEEDORES`, en `jarvis/backend.py`.

## Limitaciones

- **Idioma**: la interfaz y las instrucciones internas están en español. Contesta en otros idiomas si le hablas en
  ellos, pero no está traducido.
- **Calidad según el modelo**: está afinado con Claude. Con modelos pequeños o locales entiende peor las
  herramientas y manejar la pantalla puede fallar; para eso hace falta un modelo con visión.
- **Voz gratuita**: `edge` usa el servicio de lectura en voz alta de Microsoft Edge mediante la biblioteca
  `edge-tts`. No es una API con contrato: puede cambiar o dejar de funcionar, y no está pensada para uso comercial.
  Si falla, Jarvis sigue con la voz del sistema.
- **Windows**: sin Calendario de Apple, WhatsApp de escritorio, Kokoro ni Piper.
- **App del iPhone**: necesita una cuenta de desarrollador de Apple para instalarla en un iPhone y para los avisos.
- **Nombre**: «Jarvis» es un nombre de uso muy extendido, pero puede tener derechos de marca de terceros. Si vas a
  distribuir un producto con este código, valora cambiarlo (`JARVIS_NAME` cambia cómo se llama y a qué responde).

## Licencia

[PolyForm Noncommercial 1.0.0](LICENSE). Puedes usarlo, estudiarlo y modificarlo para fines no comerciales. El uso
comercial está reservado a Arintech AI: para una licencia comercial, contacta con Arintech AI.

Jarvis no está afiliado a Anthropic, OpenAI, Google, Microsoft, ElevenLabs ni a ninguna de las demás empresas
mencionadas; sus nombres y marcas pertenecen a sus dueños.
