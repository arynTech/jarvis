# Micro Remoto

Escucha desde el móvil, en directo, lo que capta el micrófono del Mac.

Vive dentro de Jarvis: Jarvis lo arranca solo al abrirse (si no está ya en marcha) y su modo escucha
(`jarvis/vigilante.py`, `/escucha on` por Telegram) lee el audio de aquí. El registro está en `~/.jarvis/micro-remoto.log`.

## Arrancar

Doble clic en **`Iniciar Micro Remoto.command`** (o `node server.js --open` en la Terminal).
Se abre el panel en `http://localhost:8765/` con un código QR.

La primera vez macOS pedirá dos permisos:
- **Micrófono** para Terminal → Permitir (si no, se oye silencio).
- **Conexiones entrantes** para `node` → Permitir (si no, el móvil no conecta).

## Escuchar en el móvil

1. El móvil en la misma Wi-Fi que el Mac.
2. Escanea el QR del panel con la cámara.
3. Toca el botón grande.
4. Para tenerla como app: Compartir → *Añadir a pantalla de inicio* (iPhone) o ⋮ → *Añadir a pantalla de inicio* (Android).

Dos modos:
- **Directo**: ≈0,4 s de retraso (más si la red va mal: la app agranda su colchón sola para no cortarse). Necesita la app abierta y la pantalla encendida.
- **Pantalla apagada**: sigue sonando con el móvil bloqueado. Unos segundos de retraso.

Fuera de casa: el panel tiene un enlace de **Tailscale** que funciona si el móvil también tiene Tailscale abierto.
El modo Directo gasta unos 60 MB/hora; Pantalla apagada, unos 30 MB/hora.

## Calidad del sonido

- Si el Mac no tiene micrófono propio (un Mac Pro o un Mac mini), se usa la entrada «Built-in Input», que es de línea, así que el micro llega muy flojo. Por eso el servidor amplifica (+30 dB por defecto, con limitador para no saturar). Se ajusta en el panel → «Amplificar».
- «Quitar zumbido eléctrico y ruido de fondo» (activado) elimina el zumbido de la red de 50 Hz y sus armónicos, los graves sordos y parte del soplido. Para la red de 60 Hz: `MAINS_HZ=60 node server.js`.
- El audio se captura con un pequeño programa nativo (`mic-capture.swift`, CoreAudio) que se compila solo la primera vez con las herramientas de Xcode. La entrada de ffmpeg para macOS pierde paquetes y provocaba cortes; si no se puede compilar, se usa ffmpeg igualmente.

## Privacidad

- El micro solo se enciende mientras alguien escucha (o el panel está a la vista) y se apaga 4 s después.
- El enlace lleva una clave secreta. «Cambiar enlace» en el panel invalida los anteriores.
- El panel solo se puede abrir desde este Mac. «Pausar micro» corta el audio a todos.
- Mientras escuchas, el Mac no se duerme (usa `caffeinate`).

## Ficheros

- `server.js`: servidor (Node, sin dependencias). ffmpeg filtra y codifica el audio.
- `mic-capture.swift` → `bin/mic-capture`: captura el micro sin perder muestras.
- `public/app.html`, `public/app.js`: la app del móvil.
- `public/panel.html`, `public/panel.js`: el panel del Mac.
- `config.json`: la clave del enlace, el micro elegido, la ganancia y el filtro (se crea solo).

Puerto distinto: `PORT=9000 node server.js`.
