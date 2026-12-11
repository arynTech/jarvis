"""El cerebro de Jarvis: qué proveedor de IA usa y cómo entra en él (inicio de sesión o clave de API).

Cada persona elige el suyo en la ventana de configuración (`jarvis-config`) o en `.env` con JARVIS_PROVIDER:

| JARVIS_PROVIDER | Cerebro                         | Cómo se entra                                              |
|-----------------|---------------------------------|------------------------------------------------------------|
| claude-code     | Claude, con Claude Code         | clave de API (ANTHROPIC_API_KEY) o tu propio Claude Code   |
| anthropic       | Claude, API directa             | clave de API (ANTHROPIC_API_KEY)                           |
| codex           | ChatGPT, con Codex de OpenAI    | inicio de sesión con tu cuenta de ChatGPT                  |
| openai          | OpenAI, API directa             | clave de API (OPENAI_API_KEY)                              |
| gemini          | Google Gemini                   | clave de API (GEMINI_API_KEY, de AI Studio)                |
| openrouter, groq, mistral, deepseek, xai | compatibles con OpenAI | clave de API de cada uno                    |
| ollama          | modelos locales con Ollama      | nada (va en tu ordenador)                                  |
| compatible      | cualquier API compatible con OpenAI | JARVIS_BASE_URL + JARVIS_API_KEY                       |

Sobre el inicio de sesión con suscripción (comprobado en las condiciones de cada proveedor, diciembre de 2026):
- Claude: Anthropic no permite que una aplicación de terceros ofrezca el inicio de sesión de claude.ai ni use los
  límites de un plan Pro/Max. Por eso Jarvis solo pide la clave de API. `claude-code` arranca el Claude Code oficial,
  sin modificar: si no hay clave, usa la sesión que esa persona ya tenga en su propio Claude Code, pero Jarvis no
  inicia ni gestiona esa sesión.
- ChatGPT: OpenAI sí lo permite en aplicaciones locales y de código abierto, a través de Codex. Para un producto de
  pago hay que pedirle permiso a OpenAI antes.
- Gemini: Google solo lo permite dentro de su propio programa oficial; aquí va con clave de API (tiene nivel gratuito).

Las claves nunca van en el código: se leen de `.env` o, mejor, del Llavero del Mac o el Administrador de credenciales
de Windows (servicio `jarvis-<proveedor>-api-key`), que es donde las guarda la ventana de configuración.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Proveedor:
    id: str
    nombre: str
    tipo: str            # "claude-code" | "anthropic" | "codex" | "openai" | "compatible"
    env_clave: str = ""  # variable de entorno de su clave de API ("" = no usa clave)
    base_url: str = ""   # solo los compatibles con OpenAI
    modelo: str = ""     # el recomendado si JARVIS_MODEL está vacío
    acceso: str = "clave"  # "clave" | "sesion" (inicio de sesión) | "clave_o_sesion" | "nada"
    web_clave: str = ""  # dónde se crea la clave


PROVEEDORES: dict[str, Proveedor] = {p.id: p for p in (
    Proveedor("claude-code", "Claude (Claude Code)", "claude-code", "ANTHROPIC_API_KEY", modelo="sonnet",
              acceso="clave_o_sesion", web_clave="https://console.anthropic.com/settings/keys"),
    Proveedor("anthropic", "Claude (API)", "anthropic", "ANTHROPIC_API_KEY", modelo="claude-sonnet-5-5",
              web_clave="https://console.anthropic.com/settings/keys"),
    Proveedor("codex", "ChatGPT (tu cuenta)", "codex", acceso="sesion"),
    Proveedor("openai", "OpenAI (API)", "openai", "OPENAI_API_KEY", modelo="gpt-5.2",
              web_clave="https://platform.openai.com/api-keys"),
    Proveedor("gemini", "Google Gemini", "compatible", "GEMINI_API_KEY",
              "https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-flash-latest",
              web_clave="https://aistudio.google.com/apikey"),
    Proveedor("openrouter", "OpenRouter", "compatible", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1",
              "openrouter/auto", web_clave="https://openrouter.ai/keys"),
    Proveedor("groq", "Groq", "compatible", "GROQ_API_KEY", "https://api.groq.com/openai/v1",
              web_clave="https://console.groq.com/keys"),
    Proveedor("mistral", "Mistral", "compatible", "MISTRAL_API_KEY", "https://api.mistral.ai/v1",
              "mistral-large-latest", web_clave="https://console.mistral.ai/api-keys"),
    Proveedor("deepseek", "DeepSeek", "compatible", "DEEPSEEK_API_KEY", "https://api.deepseek.com/v1",
              "deepseek-chat", web_clave="https://platform.deepseek.com/api_keys"),
    Proveedor("xai", "xAI (Grok)", "compatible", "XAI_API_KEY", "https://api.x.ai/v1",
              web_clave="https://console.x.ai"),
    Proveedor("ollama", "Ollama (local, gratis)", "compatible", base_url="http://localhost:11434/v1", acceso="nada"),
    Proveedor("compatible", "Otra API compatible con OpenAI", "compatible", "JARVIS_API_KEY"),
)}


def servicio(pid: str) -> str:
    """Nombre del secreto en el Llavero / Administrador de credenciales."""
    return f"jarvis-{pid}-api-key"


_guardadas: dict[str, str] = {}  # lo leído del Llavero en esta sesión (cada lectura es un proceso aparte)


def _guardada(pid: str) -> str:
    if pid not in _guardadas:
        from .config import keychain
        _guardadas[pid] = keychain(servicio(pid))
    return _guardadas[pid]


def olvidar_claves() -> None:
    """Tras guardar una clave nueva en la ventana de configuración: que se vuelva a leer."""
    _guardadas.clear()


def clave(pid: str) -> str:
    """La clave de API de ese proveedor: la guardada con la ventana de configuración (Llavero o credenciales de
    Windows) o, si no hay, la del entorno (.env). "" si no hay ninguna."""
    p = PROVEEDORES.get(pid)
    if p is None or not p.env_clave:
        return ""
    if pid == "claude-code":  # claude-code y anthropic comparten clave
        pid = "anthropic"
    if k := _guardada(pid):
        return k
    k = os.environ.get(p.env_clave, "").strip()
    return "" if k.endswith("...") else k  # «sk-ant-...» del ejemplo no es una clave


def _claude_code_instalado() -> bool:
    return bool(shutil.which("claude") or (Path.home() / ".local/bin/claude").exists()
                or (Path.home() / ".claude").exists())


def provider() -> str:
    """El proveedor elegido (JARVIS_PROVIDER). Sin elegir: el primero para el que haya una clave en `.env`; y si no
    hay ninguna, ninguno ("" → se abre la ventana de configuración, que es donde cada persona elige)."""
    p = os.environ.get("JARVIS_PROVIDER", "").strip().lower()
    if p in PROVEEDORES:
        return p
    for pid in ("anthropic", "openai", "gemini", "openrouter", "groq", "mistral", "deepseek", "xai"):
        k = os.environ.get(PROVEEDORES[pid].env_clave, "").strip()
        if k and not k.endswith("..."):
            return pid
    return ""


def proveedor() -> Proveedor | None:
    return PROVEEDORES.get(provider())


def provider_name() -> str:
    """Para los mensajes: «Ha habido un error hablando con …»."""
    p = proveedor()
    if p is None:
        return "el cerebro"
    return {"claude-code": "Claude", "anthropic": "Claude", "codex": "ChatGPT"}.get(p.id, p.nombre)


def base_url(pid: str | None = None) -> str:
    from .config import CONFIG
    p = PROVEEDORES.get(pid or provider())
    if p is None:
        return ""
    # JARVIS_BASE_URL manda en «compatible» y sirve para un Ollama en otra máquina
    return CONFIG.base_url if (p.id == "compatible" or (p.id == "ollama" and CONFIG.base_url)) else p.base_url


def modelo(pid: str | None = None) -> str:
    """El modelo que toca con este proveedor: JARVIS_MODEL o, si está vacío, el recomendado."""
    from .config import CONFIG
    p = PROVEEDORES.get(pid or provider())
    return CONFIG.model or (p.modelo if p else "")


def preparar() -> None:
    """Deja la clave del proveedor elegido en el entorno de este proceso (solo en memoria), que es donde la buscan
    los SDK. Se llama una vez, antes de crear el cerebro."""
    p = proveedor()
    if p is None or not p.env_clave:
        return
    if k := clave(p.id):
        os.environ[p.env_clave] = k
    else:
        os.environ.pop(p.env_clave, None)  # ni «sk-ant-...» del ejemplo
    from .config import CONFIG
    if not CONFIG.model:
        CONFIG.model = p.modelo


def make_agent(**kwargs: Any):
    preparar()
    p = proveedor()
    if p is None:
        raise RuntimeError(missing_key_message())
    if p.tipo == "claude-code":
        from .agent_claude_code import ClaudeCodeJarvis
        return ClaudeCodeJarvis(**kwargs)
    if p.tipo == "codex":
        from .agent_codex import CodexJarvis
        return CodexJarvis(**kwargs)
    if p.tipo == "openai":
        from .agent_openai import OpenAIJarvis
        return OpenAIJarvis(**kwargs)
    if p.tipo == "compatible":
        from .agent_compat import CompatJarvis
        return CompatJarvis(**kwargs)
    from .agent import Jarvis
    return Jarvis(**kwargs)


def texto(system: str, prompt: str, timeout: float = 180) -> str:
    """Una respuesta suelta, sin herramientas ni memoria, con el cerebro elegido (resúmenes y cosas así)."""
    preparar()
    p = proveedor()
    if p is None:
        raise RuntimeError(missing_key_message())
    if p.tipo == "anthropic":
        import anthropic
        msg = anthropic.Anthropic(timeout=timeout).messages.create(
            model=modelo(), max_tokens=1024, system=system, messages=[{"role": "user", "content": prompt}])
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
    if p.tipo == "openai":
        import openai
        resp = openai.OpenAI(timeout=timeout).responses.create(model=modelo(), instructions=system, input=prompt)
        return (resp.output_text or "").strip()
    if p.tipo == "compatible":
        import openai
        client = openai.OpenAI(base_url=base_url() or None, api_key=clave(p.id) or "sin-clave", timeout=timeout)
        resp = client.chat.completions.create(model=modelo(), messages=[
            {"role": "system", "content": system}, {"role": "user", "content": prompt}])
        return (resp.choices[0].message.content or "").strip()
    if p.tipo == "claude-code":
        from .config import CONFIG
        from .vigilante import _claude_solo
        return _claude_solo(system, prompt, model=CONFIG.cc_model, timeout=timeout)
    # ChatGPT (Codex): por su agente, que es quien tiene la sesión
    return make_agent().ask(f"{system}\n\n{prompt}").strip()


def model_label() -> str:
    from .config import CONFIG
    p = proveedor()
    if p is None:
        return "sin configurar"
    if p.id == "claude-code":
        return f"{CONFIG.cc_model} (Claude Code)"
    if p.id == "codex":
        return f"{CONFIG.codex_model or 'Codex'} (ChatGPT)"
    return f"{modelo()} ({p.nombre})"


def missing_key_message(env_path: Any = None) -> str | None:
    """Qué falta para poder pensar (None si está todo). Es lo que enseña la ventana de configuración."""
    p = proveedor()
    if p is None:
        return ("Jarvis todavía no tiene cerebro: elige un proveedor de IA (Claude, ChatGPT, Gemini, Ollama…) "
                "en la ventana de configuración.")
    if p.id == "codex":
        # La cuenta de ChatGPT se pide al pensar por primera vez (agent_codex abre la página de entrar).
        from .agent_codex import NO_CODEX, codex_bin
        return None if codex_bin() else NO_CODEX
    if p.id == "claude-code":
        # Con clave de API, o con el Claude Code que la persona ya use en este ordenador
        if clave(p.id) or _claude_code_instalado():
            return None
        return ("Falta la clave de API de Claude. Créala en console.anthropic.com y pégala en la ventana de "
                "configuración (o en ANTHROPIC_API_KEY).")
    if p.id == "compatible" and not base_url(p.id):
        return "Falta la dirección de la API (JARVIS_BASE_URL)."
    if p.acceso == "clave" and p.id != "compatible" and not clave(p.id):
        return f"Falta la clave de API de {p.nombre} ({p.env_clave}). Pégala en la ventana de configuración."
    if p.id != "ollama" and not modelo(p.id):
        return f"Falta elegir el modelo de {p.nombre} (JARVIS_MODEL)."
    if p.id == "ollama" and not modelo(p.id):
        return "Falta elegir el modelo de Ollama (JARVIS_MODEL), por ejemplo uno que ya tengas con `ollama list`."
    return None
