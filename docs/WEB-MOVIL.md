# Web móvil de Jarvis: cómo ponerla en marcha

Una web privada para el iPhone, instalada como una app, con:

- el estado del PC y de Jarvis;
- los recordatorios y tareas que Jarvis tiene programados;
- los avisos importantes y urgentes.

No puede pedirle nada a Jarvis. Para eso tiene un botón que abre tu chat de Telegram con él.

Solo funciona con el PC encendido, porque la web vive en el PC.

## Lo que necesitas (una sola vez)

| Qué | De dónde | Coste | Permisos |
|---|---|---|---|
| Tailscale en el PC | tailscale.com/download (Windows) | Gratis (uso personal) | Crea una red privada (un adaptador VPN) entre tus aparatos |
| Tailscale en el iPhone | App Store, «Tailscale» | Gratis | Un perfil VPN en el iPhone |
| iOS 16.4 o más | — | — | Para los avisos de una web instalada |

Entra en las dos apps de Tailscale con la **misma cuenta** (Google, Apple o Microsoft).

## Pasos en el PC

En la carpeta de Jarvis, en una ventana de PowerShell:

1. Instala Tailscale y entra con tu cuenta.
2. En login.tailscale.com, en **DNS**, activa **MagicDNS** y **HTTPS Certificates** (si no lo están ya).
3. Configura la web. Sale tu dirección `https://<tu-pc>.<tu-red>.ts.net` y te pregunta si la publica solo dentro de tu red; responde `s`:

   ```
   .venv\Scripts\python.exe -m jarvis.movil --configurar
   ```

4. Haz que arranque sola cada vez que abres Jarvis:

   ```
   .venv\Scripts\python.exe -m jarvis.movil --con-jarvis si
   ```

   Y arráncala ahora, sin esperar a reiniciar Jarvis. Deja esa ventana abierta, o cierra y vuelve a abrir Jarvis:

   ```
   .venv\Scripts\python.exe -m jarvis.movil
   ```

## Pasos en el iPhone

1. Abre Tailscale y comprueba que está **conectado**.
2. En **Safari**, abre la dirección del paso 3 del PC.
3. Pulsa Compartir → **«Añadir a pantalla de inicio»**. **Ciérrala en Safari y ábrela desde el icono.** Lo que hagas en Safari no vale para el icono.
4. En el PC, saca un código de alta. Vale 10 minutos y una sola vez:

   ```
   .venv\Scripts\python.exe -m jarvis.movil --alta
   ```

5. En la app del iPhone, escribe ese código y pulsa **«Dar de alta con Face ID»**. Cuando pregunte dónde guardar la llave, elige **Contraseñas** (no Microsoft ni Google Authenticator) y acepta el Face ID. Ya estás dentro.
6. Dentro, ve a **Avisos → «Activar avisos en este iPhone»** y acepta. Pulsa **«Probar importante»** y **«Probar urgente»** para comprobarlo.

Desde entonces, para entrar: **solo Face ID**.

## Lo que conviene saber

- **Urgentes:** se repiten cada minuto hasta que los abras (15 min como mucho). **Con el iPhone en silencio o en No molestar NO suenan.** Ninguna web puede saltarse eso; solo las apps con «Alertas críticas» de Apple, como Pushover. Si algún día lo quieres, Jarvis ya sabe usar Pushover (`python -m jarvis.pushover --conectar`).
- **Sesión:** se cierra tras 15 min sin usarla y a las 8 h como máximo.
- **Fallos:** cada intento fallido te avisa por la web y por Telegram. Tras 3 fallos se bloquea 1 min; si sigue, 5 min, 15 min, 1 h y 24 h. Para quitar un bloqueo desde el PC:

  ```
  .venv\Scripts\python.exe -m jarvis.movil --desbloquear
  ```

- **Pánico** (en la web: Seguridad → PÁNICO, o en el PC: `--panico`): cierra todas las sesiones, anula todos los aparatos, quita el túnel de Tailscale y deja la web cerrada. Para volver a abrirla, `--rearmar` y luego `--alta` otra vez.
- **Ver cómo está todo:**

  ```
  .venv\Scripts\python.exe -m jarvis.movil --estado
  ```

- **La clave de los avisos** está en el Administrador de credenciales de Windows, como `jarvis-movil-vapid`. No hay ninguna en archivos.
- **Si pierdes el iPhone:** pulsa pánico desde el PC.
