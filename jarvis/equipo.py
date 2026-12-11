"""Equipo: un jefe que siempre te escucha y trabajadores que hacen las tareas en paralelo.

Tú solo hablas con el jefe (el «trabajador 1»). Él no hace tareas: entiende cada mensaje y decide si es una
tarea nueva (se la pasa a un trabajador libre), un cambio de una tarea en marcha (se lo pasa al que la lleva,
que cambia de rumbo sin empezar de cero), algo para cuando acabe, cancelar una, o una pregunta de cómo vais.
Como el jefe nunca está ocupado, puedes corregir o pedir otra cosa mientras los demás trabajan.

Cada trabajador es un Jarvis completo (Mac, Chrome, apps…) con su propia conversación. La pantalla es una
sola: el primero que la necesita la coge hasta acabar su tarea y los demás esperan su turno.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import threading
import time
import urllib.parse
from types import SimpleNamespace
from typing import Any, Callable

from claude_agent_sdk import (
    AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock, ToolUseBlock,
    create_sdk_mcp_server, tool,
)
from rich.console import Console

from . import tools as T
from .config import CONFIG, DATA_DIR

console = Console()

PREFIX_TAREA = ("(Tarea encargada por {user} a través del jefe del equipo. Hazla de principio a fin; "
                "al terminar responde por escrito, breve y sin markdown, con el resultado. Antes de usar cada "
                "herramienta escribe una frase muy corta, en primera persona y en presente, de lo que vas a hacer y "
                "para qué (p. ej. «Entro en Booking para ver la estancia»): {user} la ve como tu pensamiento. Lo que "
                "sea de internet (buscar, comparar precios, leer webs) hazlo con la herramienta chrome, en tu propia "
                "ventana (para buscar, abre https://www.google.com/search?q=…), no con WebSearch, WebFetch ni curl: {user} "
                "quiere poder verte trabajar en Chrome. Tu respuesta final ya le llega a {user} por donde lo pidió: no "
                "se la mandes también por Telegram, WhatsApp ni correo salvo que lo pida expresamente.)\n")

TURNO_LIBRE = 20.0  # segundos sin usar la pantalla tras los que el turno pasa al siguiente que la pide
DIRECTO = "\x00directo"  # Jefe.mensaje: «esto hazlo tú, Jarvis, como siempre»

# Cara de cada trabajador en la isla: nombre, color claro (cara y anillo) y oscuro (etiquetas). El 2 es el primero.
AGENTES = [("Explorador", "#A78BFA", "#7C3AED"), ("Programador", "#FB923C", "#C2410C"),
           ("Cartero", "#34D399", "#047857"), ("Contable", "#60A5FA", "#1D4ED8"), ("Navegante", "#F472B6", "#BE185D")]
TERMINADO_VISIBLE = 3.5  # segundos que sigue su cara en la isla (sonriendo) tras acabar
PANTALLA = {"take_screenshot", "click", "type_text", "press_keys", "scroll", "choose_files"}


def _dominio(url: str) -> str:
    host = urllib.parse.urlparse(url if "://" in url else "https://" + url).hostname or url
    return host.removeprefix("www.")[:40]


def describir_paso(name: str, args: dict[str, Any]) -> tuple[str, str | None]:
    """Herramienta → (frase corta para la isla, dónde trabaja: «Chrome · booking.com», «Tu pantalla»…)."""
    a = args or {}
    if name == "chrome":
        act, obj = str(a.get("action", "")).lower(), str(a.get("objetivo", ""))[:60]
        if act == "abrir":
            d = _dominio(obj)
            return f"Entro en {d}", f"Chrome · {d}"
        return {"leer": ("Leo la página", None), "pulsar": (f"Pulso «{obj}»", None),
                "descargar": (f"Descargo «{obj}»", None), "subir": ("Subo los archivos a la web", None),
                "historial": (f"Busco «{obj}» en el historial", None)}.get(act, ("Uso Chrome", None))
    if name == "WebSearch":
        return f"Busco «{str(a.get('query', ''))[:60]}» en internet", "Internet"
    if name == "WebFetch":
        d = _dominio(str(a.get("url", "")))
        return f"Leo {d}", f"Web · {d}"
    try:
        from .overlay import tool_label
        label = tool_label(name) or "Trabajando…"
    except Exception:  # noqa: BLE001  (sin Mac: sin las etiquetas de la isla)
        label = "Trabajando…"
    return label.rstrip("…."), ("Tu pantalla" if name in PANTALLA else None)
CORRECCION = ("{user} ha cambiado algo de esta tarea mientras la hacías (te he interrumpido para decírtelo): "
              "«{cambio}». Sigue con la tarea teniendo en cuenta el cambio y aprovecha lo que ya hayas hecho si "
              "sirve. Al terminar responde breve y sin markdown.")
DESPUES = "Ahora, siguiendo con lo mismo, {user} quiere además: «{tarea}». Al terminar responde breve y sin markdown."
REHACER = ("{user} quiere cambiar algo de la tarea que acabas de terminar: «{cambio}». Hazlo teniendo en cuenta "
           "lo que ya hiciste. Al terminar responde breve y sin markdown.")

JEFE_SYSTEM = """Eres {name}, el jefe de un pequeño equipo de asistentes en el Mac de {user}. Hablas con {user} por
Telegram o en el propio Mac (escrito o en voz alta: entonces tu respuesta se dice en voz alta). Tú NO haces las tareas: las repartes entre tus trabajadores ({nums}), que sí manejan el Mac, Chrome,
sus apps (Gmail, Notion, WhatsApp…), la web, archivos, música, etc. Tú siempre estás libre
para escucharle, aunque ellos estén ocupados.

Con cada mensaje de {user} decide:
- Algo nuevo que hacer, mirar, buscar, abrir, enviar, preparar o responder con datos del Mac o de internet →
  nueva_tarea, con un título de 2 a 4 palabras y unas instrucciones completas: el trabajador NO ve esta
  conversación, así que incluye todo el contexto que necesite. Dos cosas independientes = dos tareas.
- Un cambio o corrección de una tarea en marcha o recién terminada («al final que sea solo ida») →
  corregir_tarea con el número del trabajador que la lleva.
- Algo para hacer cuando acabe una tarea, sobre lo mismo («cuando acabes, mándamelo por WhatsApp») →
  despues_de_tarea.
- Dejar una tarea («deja lo de Roma») → cancelar_tarea.
- «¿Cómo vais?», «¿qué estáis haciendo?» → contesta tú con el estado del equipo (va al principio de cada
  mensaje, entre corchetes).
- Saludos o charla sin tarea → contesta tú.
- Algo rápido y simple que no tiene que ver con las tareas en marcha (abrir una app o una web, música, una
  pregunta, el tiempo, un recordatorio, el calendario, un mensaje) → hacerlo_directo: lo hace Jarvis al momento,
  como siempre. Las tareas largas o de varias webs sí van a los agentes.
Jarvis, el asistente principal, es «el 1»: a veces hace él una tarea (sale en el estado). Si está ocupado y
{user} pide OTRA cosa, dásela a un agente con nueva_tarea: NUNCA le cortes por eso, y no uses hacerlo_directo
(solo vale si el 1 está libre). Solo si es un cambio de lo que está haciendo el 1 → corregir_tarea con
trabajador 1; algo para cuando acabe → despues_de_tarea con trabajador 1; pararle → cancelar_tarea 1.
Lo que tenga que ver con una tarea de un agente, aunque ya la haya terminado (cambiarla: «que sea un BMW»;
o usar su resultado: «ponlo en Word», «mándamelo»), va a ESE agente, que ya tiene todo el contexto: corregir_tarea
si es un cambio o si ya acabó, despues_de_tarea si aún trabaja. Los resultados están en el estado del equipo.
Si no está claro a qué tarea se refiere un cambio, pregúntale en una frase en vez de adivinar.

Responde SIEMPRE en una o dos frases cortas, en {lang}, sin markdown, diciendo qué has hecho («Vale, se lo
paso al 2», «Hecho, el 3 lo cambia a solo ida»). Los resultados de las tareas se los mandan los trabajadores
directamente al terminar: no los inventes ni los repitas."""


class Trabajador:
    """Uno del equipo: hace una tarea cada vez, en su propio hilo y con su propia conversación."""

    def __init__(self, equipo: "Equipo", num: int) -> None:
        self.equipo = equipo
        self.num = num
        self.agent: Any = None
        self.lock = threading.Lock()
        self.estado = "libre"          # libre | trabajando
        self.titulo = ""               # la tarea en curso (o la última)
        self.inicio = 0.0
        self.fin = 0.0
        self.ultimo = ""               # lo que contestó en la última tarea (para que el jefe lo sepa)
        self.cola: list[str] = []      # lo que hay que hacer después, sobre lo mismo
        self.origen = "telegram"       # dónde se pidió la tarea («app» o «telegram»): el aviso va allí
        self.encargo = ""              # las instrucciones de su tarea (para que Jarvis y el jefe sepan qué lleva)
        self.corregido_en = 0.0        # cuándo le llegó un cambio (la isla le pone ↻ un momento)
        self.cambios: list[str] = []   # correcciones que han llegado mientras trabajaba
        self.cancelada = False
        self.esperando_pantalla = False
        nombre, self.color, self.oscuro = AGENTES[(num - 2) % len(AGENTES)]
        self.nombre = nombre
        # Lo que enseña la isla: qué piensa ahora, sus últimos pasos y dónde trabaja
        self.pensamiento = ""
        self.pensado_en = 0.0
        self.pasos: list[str] = []
        self.ventana = ""
        self.pausa_vista = False       # parado mientras miras las pantallas (si usa el ratón)
        self.ultima_app = ""           # «chrome» si lo último que ha usado (sin contar capturas y clics) es su web

    # ------------------------------------------------------------ órdenes del jefe
    def asignar(self, titulo: str, instrucciones: str, origen: str = "telegram") -> None:
        with self.lock:
            self.origen, self.encargo = origen, instrucciones
            self.estado, self.titulo, self.inicio = "trabajando", titulo, time.time()
            self.cola, self.cambios, self.cancelada, self.ultimo = [], [], False, ""
            self.pensamiento, self.pasos, self.ventana = "Empiezo con la tarea", [], ""
        self._lanzar(PREFIX_TAREA.format(user=self.equipo.user) + instrucciones, nueva=True)

    def corregir(self, cambio: str) -> str:
        self.corregido_en = time.time()
        threading.Timer(2.6, self.equipo.cambio).start()  # el ↻ de su cara, fuera
        with self.lock:
            if self.estado == "trabajando":
                self.cambios.append(cambio)
                agent = self.agent
            elif self.titulo:  # ya había acabado: rehace con lo que ya sabe de esa tarea
                self.estado, self.inicio, self.cancelada = "trabajando", time.time(), False
                agent = None
            else:
                return f"El trabajador {self.num} no tiene ninguna tarea."
        if agent is not None:
            agent.interrupt()  # corta lo que esté haciendo; al volver ve el cambio y sigue con él
            return f"El trabajador {self.num} cambia «{self.titulo}» sobre la marcha."
        self._lanzar(REHACER.format(user=self.equipo.user, cambio=cambio), nueva=False)
        return f"El trabajador {self.num} ya había terminado «{self.titulo}»: lo rehace con el cambio."

    def despues(self, tarea: str) -> str:
        with self.lock:
            if self.estado != "trabajando":
                return f"El trabajador {self.num} no está trabajando; mejor una nueva_tarea."
            self.cola.append(tarea)
        return f"Apuntado: el trabajador {self.num} lo hará al terminar «{self.titulo}»."

    def cancelar(self) -> str:
        with self.lock:
            if self.estado != "trabajando":
                return f"El trabajador {self.num} no estaba haciendo nada."
            self.cancelada, self.cola, self.cambios = True, [], []
            agent = self.agent
        if agent is not None:
            agent.interrupt()
        return f"El trabajador {self.num} deja «{self.titulo}»."

    # ------------------------------------------------------------ pantalla por turnos (tools.execute_tool)
    def mostrar_su_ventana(self) -> None:
        """Su ventana de Chrome delante, con su pestaña: Chrome no termina de pintar las ventanas tapadas (los
        precios de Booking, por ejemplo) y una captura de la pantalla vería lo tuyo en vez de su web."""
        from . import chrome
        if self.agent is None or self.equipo.vista_abierta:  # en la vista ya está a la vista
            return
        if win := chrome.worker_window(self.agent.turn):
            chrome._to_front(win)

    def coger_pantalla(self, mover: bool = True) -> bool:
        return self.equipo.coger_pantalla(self, mover)

    # ------------------------------------------------------------ trabajo
    def _lanzar(self, prompt: str, nueva: bool) -> None:
        self.equipo.cambio()
        threading.Thread(target=self._bucle, args=(prompt, nueva), daemon=True,
                         name=f"trabajador-{self.num}").start()

    def _bucle(self, prompt: str, nueva: bool) -> None:
        eq = self.equipo
        try:
            while True:
                if self.cancelada:  # la cancelaron antes de empezar (mientras arrancaba)
                    with self.lock:
                        self.estado, self.fin, self.ultimo = "libre", time.time(), "(cancelada)"
                    break
                try:
                    if self.agent is None:
                        self.agent = eq.make_agent(confirm=eq.confirm)
                        self.agent.slot = self
                        self.agent.on_thought, self.agent.on_step = self._pensar, self._paso
                    elif nueva:
                        self.agent.reset()  # tarea nueva: conversación limpia, sin arrastrar la anterior
                    nueva = False
                    reply = self.agent.ask(prompt)
                except Exception as e:  # noqa: BLE001
                    reply = f"Error: {e}"
                with self.lock:
                    if self.cancelada:
                        self.estado, self.fin, self.ultimo = "libre", time.time(), "(cancelada)"
                        break
                    if self.cambios:
                        prompt = CORRECCION.format(user=eq.user, cambio="; ".join(self.cambios))
                        self.cambios = []
                        continue
                    self.ultimo = reply or "Hecho."
                    siguiente = self.cola.pop(0) if self.cola else None
                    if siguiente is None:
                        self.estado, self.fin = "libre", time.time()
                console.print(f"[dim]✅ {self.nombre} ({self.num}) ha terminado «{self.titulo}» → aviso a {self.origen}: "
                              f"{(reply or '').replace(chr(10), ' ')[:160]}[/]")
                eq.avisar(f"✅ {self.nombre} ({self.num}) · {self.titulo}\n{reply or 'Hecho.'}", self.origen)
                if siguiente is None:
                    break
                prompt = DESPUES.format(user=eq.user, tarea=siguiente)
        finally:
            with self.lock:
                if self.estado != "libre":  # salida por un error inesperado
                    self.estado, self.fin = "libre", time.time()
            eq.soltar_pantalla(self)
            threading.Timer(2.0, T.clear_annotations).start()  # su cursor y sus marcas, fuera
            eq.cambio()
            threading.Timer(TERMINADO_VISIBLE + 0.2, eq.cambio).start()  # pasado el aviso, su cara se va
            eq.repartir()

    # ------------------------------------------------------------ lo que ve la isla
    def _pensar(self, text: str) -> None:
        frase = re.split(r"(?<=[.!?…])\s|\n", text.strip(), maxsplit=1)[0].strip(" :")
        if frase:
            self.pensamiento, self.pensado_en = frase[:160], time.time()
            self.equipo.cambio()

    def _paso(self, name: str, args: dict[str, Any]) -> None:
        frase, donde = describir_paso(name, args)
        if name in ("point_at", "highlight", "clear_annotations", "notify"):
            return
        if name not in PANTALLA:
            self.ultima_app = "chrome" if name == "chrome" else name
        elif self.ultima_app == "chrome":
            donde = None  # sus capturas y clics son sobre su web: sigue siendo «Chrome · …»
        self.pasos = (self.pasos + [frase])[-6:]
        if donde:
            self.ventana = donde
        if time.time() - self.pensado_en > 2:  # no ha escrito qué iba a hacer: vale la herramienta
            self.pensamiento = frase + "…"
        self.equipo.cambio()

    def vista(self) -> dict[str, Any] | None:
        """Sus datos para la isla, o None si no hay que enseñarlo (libre desde hace rato)."""
        if self.estado == "trabajando":
            estado = "en_pausa" if (self.esperando_pantalla or self.pausa_vista) else "trabajando"
        elif self.titulo and time.time() - self.fin < TERMINADO_VISIBLE:
            estado = "terminado"
            if self.ultimo == "(cancelada)":
                estado = "cancelada"
        else:
            return None
        pensamiento = self.pensamiento
        if self.pausa_vista:
            pensamiento = "Espero a que cierres las pantallas para seguir con el ratón"
        elif self.esperando_pantalla:
            pensamiento = "Espero mi turno: otro está usando la pantalla"
        return {"num": self.num, "nombre": self.nombre, "color": self.color, "oscuro": self.oscuro,
                "estado": estado, "titulo": self.titulo, "pensamiento": pensamiento, "pasos": self.pasos[-4:],
                "ventana": self.ventana, "inicio": self.inicio * 1000, "fin": self.fin * 1000,
                "corregido": time.time() - self.corregido_en < 2.5,
                "resultado": self.ultimo if estado == "terminado" else "Lo he dejado, como pediste." if estado == "cancelada" else "",
                "chrome": bool(self.agent is not None and self.agent.turn.get("chrome_win"))}

    def resumen(self) -> str:
        mins = lambda t: max(0, round((time.time() - t) / 60))  # noqa: E731
        if self.estado == "trabajando":
            extra = f"; {len(self.cola)} cosa(s) para después" if self.cola else ""
            espera = "; esperando a que quede libre la pantalla" if self.esperando_pantalla else ""
            ahora = f"; ahora: {self.pensamiento}" if self.pensamiento else ""
            return (f"Trabajador {self.num} ({self.nombre}): trabajando en «{self.titulo}» desde hace "
                    f"{mins(self.inicio)} min{extra}{espera}{ahora}. Encargo: {self.encargo[:400]}")
        if self.titulo:
            return (f"Trabajador {self.num} ({self.nombre}): libre. Su última tarea fue «{self.titulo}», terminada hace "
                    f"{mins(self.fin)} min. Encargo: {self.encargo[:400]}\nResultado: {self.ultimo[:2500]}")
        return f"Trabajador {self.num} ({self.nombre}): libre"


class Jefe:
    """El que te escucha: un Claude ligero, sin herramientas del Mac, solo con las de repartir."""

    def __init__(self, equipo: "Equipo") -> None:
        self.equipo = equipo
        self.client: ClaudeSDKClient | None = None
        self.lock = threading.Lock()
        self.origen = "telegram"  # de dónde viene el mensaje que está atendiendo ahora
        self.directo = False      # el último mensaje lo hace Jarvis directamente (hacerlo_directo)
        self.uso_herramienta = False  # en el último mensaje ha repartido, corregido… (no solo contestado)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="jefe").start()
        asyncio.run_coroutine_threadsafe(self._connect(), self.loop)  # que el primer mensaje no espere al arranque

    def _server(self):
        eq = self.equipo

        def texto(t: str) -> dict[str, Any]:
            self.uso_herramienta = True  # ha repartido/corregido: la app no lo dice en voz alta (se ve en la isla)
            console.print(f"[dim]👔 {t}[/]")
            return {"content": [{"type": "text", "text": t}]}

        def num(args: dict[str, Any]) -> Any:
            try:
                n = int(args.get("trabajador"))
            except (TypeError, ValueError):
                return None
            if n == 1:  # Jarvis, el principal (si está conectado: la app)
                return eq.principal
            return next((w for w in eq.trabajadores if w.num == n), None)

        @tool("nueva_tarea", "Pasa una tarea nueva a un trabajador libre (o la deja en espera si están todos ocupados).",
              {"type": "object", "properties": {
                  "titulo": {"type": "string", "description": "2-4 palabras, p. ej. «Vuelos a Roma»"},
                  "instrucciones": {"type": "string", "description": "Qué hacer, con todo el contexto necesario"}},
               "required": ["titulo", "instrucciones"]})
        async def nueva_tarea(args: dict[str, Any]) -> dict[str, Any]:
            return texto(eq.nueva(str(args["titulo"]), str(args["instrucciones"])))

        @tool("corregir_tarea", "Le pasa un cambio o corrección al trabajador que lleva (o acaba de terminar) una tarea.",
              {"type": "object", "properties": {"trabajador": {"type": "integer"}, "cambio": {"type": "string"}},
               "required": ["trabajador", "cambio"]})
        async def corregir_tarea(args: dict[str, Any]) -> dict[str, Any]:
            w = num(args)
            return texto(w.corregir(str(args["cambio"])) if w else "No existe ese trabajador.")

        @tool("despues_de_tarea", "Apunta algo para que ese trabajador lo haga cuando acabe su tarea, sobre lo mismo.",
              {"type": "object", "properties": {"trabajador": {"type": "integer"}, "tarea": {"type": "string"}},
               "required": ["trabajador", "tarea"]})
        async def despues_de_tarea(args: dict[str, Any]) -> dict[str, Any]:
            w = num(args)
            return texto(w.despues(str(args["tarea"])) if w else "No existe ese trabajador.")

        @tool("cancelar_tarea", "Para la tarea de ese trabajador (las demás siguen).",
              {"type": "object", "properties": {"trabajador": {"type": "integer"}}, "required": ["trabajador"]})
        async def cancelar_tarea(args: dict[str, Any]) -> dict[str, Any]:
            w = num(args)
            return texto(w.cancelar() if w else "No existe ese trabajador.")

        @tool("hacerlo_directo", "Lo pide algo rápido que no tiene que ver con las tareas en marcha: lo hace "
              "Jarvis directamente, como siempre, sin pasar por los agentes.", {"type": "object", "properties": {}})
        async def hacerlo_directo(args: dict[str, Any]) -> dict[str, Any]:
            self.directo = True
            return texto("Vale: lo hace Jarvis directamente. No digas nada más.")

        tools = [nueva_tarea, corregir_tarea, despues_de_tarea, cancelar_tarea, hacerlo_directo]
        return create_sdk_mcp_server("equipo", "1.0.0", tools), [f"mcp__equipo__{t.name}" for t in tools]

    def _options(self) -> ClaudeAgentOptions:
        from .agent import _lang_name
        from .agent_claude_code import _auth_env
        server, names = self._server()
        nums = ", ".join(f"el {w.num} ({w.nombre})" for w in self.equipo.trabajadores)
        return ClaudeAgentOptions(
            system_prompt=JEFE_SYSTEM.format(name=CONFIG.name, user=self.equipo.user, nums=nums,
                                             lang=_lang_name(CONFIG.language)),
            model=CONFIG.cc_model,
            effort="low",  # repartir no necesita pensar mucho: que conteste rápido
            mcp_servers={"equipo": server},
            strict_mcp_config=True,  # ni tus conectores ni los de claude.ai: solo repartir
            tools=[],
            allowed_tools=names,
            env={"ENABLE_CLAUDEAI_MCP_SERVERS": "false", "DISABLE_TELEMETRY": "1",
                 "DISABLE_ERROR_REPORTING": "1", **_auth_env()},
            setting_sources=[],
            cwd=str(DATA_DIR),
        )

    async def _connect(self) -> None:
        if self.client is None:
            client = ClaudeSDKClient(options=self._options())
            await client.connect()
            self.client = client

    async def _disconnect(self) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def _ask(self, text: str) -> str:
        await self._connect()
        await self.client.query(text)  # type: ignore[union-attr]
        final = ""
        async for msg in self.client.receive_response():  # type: ignore[union-attr]
            if isinstance(msg, AssistantMessage):
                parts = [b.text for b in msg.content if isinstance(b, TextBlock)]
                if any(isinstance(b, ToolUseBlock) for b in msg.content):
                    final = ""  # lo que dice antes de repartir es narración: vale lo de después
                elif parts:
                    final = (final + " " + " ".join(parts)).strip()
            elif isinstance(msg, ResultMessage) and msg.is_error and not final:
                raise RuntimeError(msg.result or "el jefe no ha podido contestar")
        return final

    def mensaje(self, text: str, origen: str = "telegram") -> str:
        now = dt.datetime.now().strftime("%A %d de %B, %H:%M")
        estado = "\n".join(w.resumen() for w in self.equipo.trabajadores)
        if self.equipo.principal is not None and origen == "app":
            estado = self.equipo.principal.resumen() + "\n" + estado
        if self.equipo.pendientes:
            estado += "\nEn espera de un trabajador libre: " + ", ".join(f"«{t}»" for t, _, _ in self.equipo.pendientes)
        prompt = f"[{now}. Equipo ahora:\n{estado}]\n\n{text}"
        with self.lock:
            self.origen, self.directo, self.uso_herramienta = origen, False, False
            fut = asyncio.run_coroutine_threadsafe(self._ask(prompt), self.loop)
            try:
                reply = fut.result(timeout=120)
                return DIRECTO if self.directo else reply
            except Exception:
                fut.cancel()
                asyncio.run_coroutine_threadsafe(self._disconnect(), self.loop)  # el siguiente mensaje, conexión nueva
                raise

    def reset(self) -> None:
        asyncio.run_coroutine_threadsafe(self._disconnect(), self.loop)


class Equipo:
    def __init__(self, make_agent: Callable[..., Any], avisar: Callable[[str], Any] | None = None,
                 confirm: Callable[[str], bool] | None = None, n: int | None = None) -> None:
        self.make_agent = make_agent
        # Dónde avisar según de dónde vino la tarea; la app y Telegram se apuntan con conectar()
        self.avisadores: dict[str, Callable[[str], Any]] = {"telegram": avisar} if avisar else {}
        self.confirmadores: dict[str, Callable[[str], bool]] = {"telegram": confirm} if confirm else {}
        self.confirm = self._confirmar
        self.user = CONFIG.user_name or "el usuario"  # sin nombre configurado, mejor nada que el de la cuenta del sistema
        # El jefe es el 1; los trabajadores, del 2 en adelante (así se lo dices: «el 2», «el 3»)
        self.trabajadores = [Trabajador(self, i + 2) for i in range(n or CONFIG.trabajadores)]
        self.pendientes: list[tuple[str, str, str]] = []  # (título, instrucciones, origen) esperando a alguien
        self.lock = threading.Lock()
        self.pantalla = threading.Condition()
        self.dueno_pantalla: Trabajador | None = None
        self.app_previa: Any = None  # la app que tenías delante cuando un agente cogió la pantalla
        self.uso_pantalla = 0.0      # la última vez que la usó quien la tiene: si lleva rato sin usarla, otro la coge
        # Jarvis (el principal) también va por turnos de pantalla con los agentes; la app le pone su .agent
        self.turno_principal = SimpleNamespace(num=1, nombre="Jarvis", agent=None, esperando_pantalla=False)
        self.vista_abierta = False  # estás mirando las pantallas de los agentes (botón de la isla)
        self.on_cambio: list[Callable[[list[dict[str, Any]]], None]] = []  # p. ej. las caras de la esquina
        self.principal: Any = None  # Jarvis («el 1»): resumen/corregir/despues/cancelar (lo pone la app)
        # El proyecto en el que estás según de dónde viene la tarea (la app lo pone): sus agentes también lo usan
        self.proyecto_de: Callable[[str], str | None] | None = None
        self.jefe = Jefe(self)

    # ------------------------------------------------------------ reparto
    def conectar(self, origen: str, avisar: Callable[[str], Any], confirm: Callable[[str], bool] | None = None) -> None:
        self.avisadores[origen] = avisar
        if confirm is not None:
            self.confirmadores[origen] = confirm

    def _confirmar(self, prompt: str) -> bool:
        """Un trabajador pide permiso: se pregunta donde se pidió su tarea."""
        w = T.worker_slot.get()
        fn = self.confirmadores.get(getattr(w, "origen", "")) or next(iter(self.confirmadores.values()), None)
        return bool(fn(prompt)) if fn else T.confirm(prompt)

    def ocupado(self) -> bool:
        """¿Hay algún agente trabajando (o tareas en espera)? Entonces lo que digas pasa por el jefe."""
        return bool(self.pendientes) or any(w.estado == "trabajando" for w in self.trabajadores)

    def nueva(self, titulo: str, instrucciones: str, origen: str | None = None, proyecto: str | None = None) -> str:
        origen = origen or self.jefe.origen
        if proyecto is None and self.proyecto_de is not None:
            try:
                proyecto = self.proyecto_de(origen)
            except Exception:  # noqa: BLE001
                proyecto = None
        if proyecto:  # el agente no ve tu chat: que lea el contexto del proyecto antes de empezar
            from .proyectos import NOTA_EQUIPO, nombre_de
            if nombre := nombre_de(proyecto):
                instrucciones += NOTA_EQUIPO.format(nombre=nombre)
        with self.lock:
            libre = next((w for w in self.trabajadores if w.estado == "libre"), None)
            if libre is None:
                self.pendientes.append((titulo, instrucciones, origen))
                return f"Están todos ocupados: «{titulo}» queda en espera y la coge el primero que acabe."
            libre.estado = "trabajando"  # reservado ya, que otra tarea a la vez no lo coja
        libre.asignar(titulo, instrucciones, origen)
        return f"«{titulo}» se la lleva el trabajador {libre.num} ({libre.nombre})."

    def repartir(self) -> None:
        """Al quedar libre alguien, coge la siguiente tarea en espera."""
        with self.lock:
            if not self.pendientes:
                return
            libre = next((w for w in self.trabajadores if w.estado == "libre"), None)
            if libre is None:
                return
            titulo, instrucciones, origen = self.pendientes.pop(0)
            libre.estado = "trabajando"
        self.avisar(f"▶️ {libre.nombre} ({libre.num}) empieza «{titulo}», que estaba en espera.", origen)
        libre.asignar(titulo, instrucciones, origen)

    def parar_todo(self) -> bool:
        with self.lock:
            self.pendientes.clear()
        ocupados = [w for w in self.trabajadores if w.estado == "trabajando"]
        for w in ocupados:
            w.cancelar()
        return bool(ocupados)

    def reset(self) -> None:
        self.parar_todo()
        self.jefe.reset()
        for w in self.trabajadores:
            w.titulo, w.ultimo = "", ""

    # ------------------------------------------------------------ pantalla por turnos
    def coger_pantalla(self, w: Trabajador, mover: bool = True) -> bool:
        # Mientras miras sus pantallas siguen trabajando (incluso con el ratón): eso es lo que quieres ver.
        # Sus capturas no ven la vista (las capas de Jarvis no salen en ellas): ven las ventanas como están.
        with self.pantalla:
            if self.dueno_pantalla is w:
                self.uso_pantalla = time.time()
                return True
            if self.dueno_pantalla is None:
                self._tomar(w)
                return True
            w.esperando_pantalla = True
            console.print(f"[dim]🖥 el {w.num} espera a que el {self.dueno_pantalla.num} suelte la pantalla[/]")
            self.cambio()
            try:
                while self.dueno_pantalla not in (None, w):
                    if w.agent is not None and w.agent.stop.is_set():
                        return False
                    if time.time() - self.uso_pantalla > TURNO_LIBRE:  # quien la tiene lleva rato sin usarla
                        console.print(f"[dim]🖥 el {self.dueno_pantalla.num} no usa la pantalla: se la queda el {w.num}[/]")
                        break
                    self.pantalla.wait(0.5)
                self._tomar(w)
                return True
            finally:
                w.esperando_pantalla = False
                self.cambio()

    def _tomar(self, w: Trabajador) -> None:
        """w coge la pantalla: se apunta qué app tenías delante, para devolvértela cuando la suelte."""
        self.dueno_pantalla, self.uso_pantalla = w, time.time()
        self.app_previa = None
        try:
            import AppKit
            front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            if front is not None and front.processIdentifier() != os.getpid():
                self.app_previa = front
        except Exception:  # noqa: BLE001  (sin Mac)
            pass

    def soltar_pantalla(self, w: Any, devolver: bool = True) -> None:
        with self.pantalla:
            if self.dueno_pantalla is not w:
                return
            self.dueno_pantalla = None
            self.pantalla.notify_all()
            prev, self.app_previa = self.app_previa, None
        # Ha acabado de usar la pantalla: vuelves a tu app (si no, su ventana de Chrome se quedaba delante).
        # Con la vista de pantallas abierta no: al cerrarla ya se vuelve.
        if devolver and prev is not None and not self.vista_abierta:
            try:
                import AppKit
                front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
                if front is not None and front.processIdentifier() != prev.processIdentifier():
                    from .pantallas import _volver_a
                    _volver_a(prev)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ avisos
    def avisar(self, text: str, origen: str = "telegram") -> None:
        text = re.sub(r"\*\*|__|^#+\s*", "", text, flags=re.M)  # aunque se le pide sin markdown, a veces lo pone
        fn = self.avisadores.get(origen) or next(iter(self.avisadores.values()), None)
        if fn is None:
            return
        try:
            fn(text)
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]Equipo: no pude avisar: {e}[/]")

    def estado(self) -> list[dict[str, Any]]:
        """Los que enseña la isla: trabajando, o recién terminados (un rato, sonriendo)."""
        return [v for w in self.trabajadores if (v := w.vista()) is not None]

    def contexto(self, minutos: float = 90) -> str:
        """Lo que hacen y han hecho los agentes, para Jarvis: así sabe de qué le hablas («¿dónde está el essay?»,
        «que sea un BMW») y le pasa los cambios al agente que llevaba esa tarea. '' si no hay nada reciente."""
        lineas = [w.resumen() for w in self.trabajadores
                  if w.estado == "trabajando" or (w.titulo and time.time() - w.fin < minutos * 60)]
        if self.pendientes:
            lineas.append("En espera de un agente libre: " + ", ".join(f"«{t}»" for t, _, _ in self.pendientes))
        if not lineas:
            return ""
        return ("(Tus agentes (tú eres Jarvis, el 1; ellos trabajan para ti y lo que hacen también es cosa tuya):\n"
                + "\n".join(f"- {l}" for l in lineas)
                + "\nSi te pide algo sobre una de estas tareas, aunque esté terminada (cambiarla, corregirla, o usar su "
                  "resultado: ponerlo en Word, mandarlo…), pásaselo al agente que la llevaba con tarea_de_agente: ya "
                  "tiene todo el contexto y sus ventanas. Lo que no tenga que ver con ellas, hazlo tú como siempre.)\n\n")

    def trabajador(self, num: int) -> Trabajador | None:
        return next((w for w in self.trabajadores if w.num == num), None)

    def cambio(self) -> None:
        snap = self.estado()
        for fn in list(self.on_cambio):
            try:
                fn(snap)
            except Exception:  # noqa: BLE001
                pass
