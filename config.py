"""
Настройки агента.

Один редактируемый файл — agent.config.json. Этот модуль только читает его
и отдаёт значения функциями, чтобы изменения подхватывались без перезапуска
секций, которые меняются на лету (:think, :stream, :profile).

Приоритет источников:
    1. переменные окружения (GIGACHAT_CREDENTIALS, GIGACHAT_API_KEY, ...);
    2. api.credentials / api.api_key в agent.config.json;
    3. реестр Windows (переменная окружения, выставленная через setx).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# --- Пути ---

AGENT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = AGENT_DIR / "agent.config.json"

# Папка агента (кэш, снапшоты, история ввода) — как ~/.gigachat-agent.
agent_home = Path.home() / ".gigachat-agent"

# --- Модели и адреса GigaChat (значения по умолчанию) ---

BASE_URL = "https://api.giga.chat/v1"
MODEL = "GigaChat-3-Pro"
TEMPERATURE = 0.2
CONTEXT_LIMIT = 241_674

AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
DEFAULT_SCOPE = "GIGACHAT_API_PERS"

DEFAULT_MODELS = [
    "GigaChat-3-Pro",
    "GigaChat-3-Ultra",
    "GigaChat-3-Lightning",
    "GigaChat-2-Max",
    "GigaChat-2-Pro",
    "GigaChat-2",
]

# Лимит контекста по модели (в токенах).
#
# Значения для GigaChat-3-Pro и серии 2 получены от самого API: при
# превышении он отвечает 422 CONTEXT_TOO_LONG с точным числом
# «context too long N, maximum allowed M». Лимит нужен, чтобы полоса
# :context считала процент правильно: у GigaChat-3-Pro он вдвое меньше,
# чем у остальных моделей.
MODEL_CONTEXT_LIMITS = {
    "GigaChat-3-Pro": 241_674,
    "GigaChat-3-Ultra": 481_229,
    "GigaChat-3-Lightning": 482_368,
    "GigaChat-2": 486_671,
    "GigaChat-2-Pro": 486_671,
    "GigaChat-2-Max": 486_671,
    # Короткие алиасы старых имён.
    "GigaChat": 486_671,
    "GigaChat-Pro": 486_671,
    "GigaChat-Max": 486_671,
}

# Лимит контекста по умолчанию, если модель неизвестна.
DEFAULT_CONTEXT_LIMIT = 486_671

# --- Загрузка конфига ---

LOADED_CONFIGS: list[Path] = []
_data: dict = {}
PROJECT_ROOT: Path = Path.cwd()
_active_profile: dict | None = None


def env_value(name: str) -> str:
    """Значение переменной окружения, включая выставленные через setx.

    В новом терминале setx виден сам по себе; но агент иногда запускают из
    того же окна, где переменную только что выставили — тогда её ещё нет
    в окружении процесса, и мы читаем реестр Windows.
    """
    value = os.environ.get(name)
    if value:
        return value
    if os.name != "nt":
        return ""
    try:
        import winreg
        for hive, path in (
            (winreg.HKEY_CURRENT_USER, "Environment"),
            (winreg.HKEY_LOCAL_MACHINE,
             r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        ):
            try:
                with winreg.OpenKey(hive, path) as key:
                    raw, _ = winreg.QueryValueEx(key, name)
                    if raw:
                        return str(raw)
            except OSError:
                continue
    except ImportError:
        pass
    return ""


def _expand(value, project_root: Path):
    """Подстановки ${env:VAR}, ${agent_home}, ${project_root} в строках."""
    if isinstance(value, str):
        text = value
        if "${env:" in text:
            import re
            def repl(match):
                return env_value(match.group(1)) or ""
            text = re.sub(r"\$\{env:([A-Za-z0-9_]+)\}", repl, text)
        text = text.replace("${agent_home}", str(agent_home))
        text = text.replace("${project_root}", str(project_root))
        return text
    if isinstance(value, list):
        return [_expand(item, project_root) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item, project_root) for key, item in value.items()}
    return value


def _read_json(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[!] {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {}


def _merge(base: dict, extra: dict) -> dict:
    """Рекурсивное слияние: значения из extra переопределяют base."""
    result = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def setup(project_root: str | Path | None = None) -> Path:
    """Читает конфиги и фиксирует корень проекта. Возвращает PROJECT_ROOT."""
    global _data, PROJECT_ROOT, LOADED_CONFIGS, _active_profile

    # Путь к конфигу можно переопределить (например, в тестах).
    config_path = Path(env_value("GIGACHAT_AGENT_CONFIG") or CONFIG_PATH)

    if project_root:
        root = Path(project_root).expanduser().resolve()
    else:
        root = Path.cwd().resolve()

    data: dict = {}
    loaded: list[Path] = []

    # 1. Конфиг в папке агента (базовый).
    if config_path.is_file():
        data = _merge(data, _read_json(config_path))
        loaded.append(config_path)
        root_override = _expand(
            (data.get("paths") or {}).get("project_root") or "", root
        )
        if root_override and not project_root:
            root = Path(root_override).expanduser().resolve()

    # 2. Конфиг в корне проекта (перекрывает папку агента).
    if root:
        for name in ("agent.config.json", ".agent.config.json"):
            candidate = root / name
            if candidate.is_file() and candidate.resolve() != config_path.resolve():
                data = _merge(data, _read_json(candidate))
                loaded.append(candidate)
                break

    # 3. Переменная окружения как последняя инстанция.
    env_root = env_value("GIGACHAT_PROJECT_ROOT")
    if env_root and not project_root:
        root = Path(env_root).expanduser().resolve()

    _data = _expand(data, root)
    PROJECT_ROOT = root
    LOADED_CONFIGS = loaded
    _active_profile = None
    _apply_profile((_data.get("agent") or {}).get("profile") or "")

    global BASE_URL, MODEL, TEMPERATURE, CONTEXT_LIMIT
    api = _data.get("api") or {}
    BASE_URL = str(api.get("base_url") or BASE_URL).rstrip("/")
    MODEL = str(api.get("model") or MODEL)
    TEMPERATURE = float(api.get("temperature", TEMPERATURE) or 0)
    # context_limit: "auto"/0/пусто — брать лимит по модели (см.
    # MODEL_CONTEXT_LIMITS); число или "240k" — принудительное значение.
    raw_limit = api.get("context_limit")
    if raw_limit in (None, "", 0, "auto"):
        CONTEXT_LIMIT = context_limit_for(MODEL)
    else:
        CONTEXT_LIMIT = _parse_limit(raw_limit) or context_limit_for(MODEL)
    return PROJECT_ROOT


def context_limit_for(model: str) -> int:
    """Лимит контекста модели в токенах (для полосы :context)."""
    name = str(model or "").strip()
    if name in MODEL_CONTEXT_LIMITS:
        return MODEL_CONTEXT_LIMITS[name]
    # Реальная модель приходит с версией: "GigaChat-3-Pro:32.4.30.3".
    base = name.split(":")[0]
    return MODEL_CONTEXT_LIMITS.get(base, DEFAULT_CONTEXT_LIMIT)


def _parse_limit(value) -> int:
    """Лимит контекста: число или строка с суффиксом k/M (128k, 1M)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip().lower().replace("_", "")
    if not text:
        return 0
    multiplier = 1
    if text.endswith("m"):
        multiplier = 1_000_000
        text = text[:-1]
    elif text.endswith("k"):
        multiplier = 1_000
        text = text[:-1]
    try:
        return int(float(text) * multiplier)
    except ValueError:
        return 0


def reload() -> Path:
    return setup(PROJECT_ROOT if PROJECT_ROOT else None)


# --- Доступ к секциям ---

def section(name: str) -> dict:
    value = _data.get(name)
    return value if isinstance(value, dict) else {}


def paths() -> dict:
    return section("paths")


def profiles() -> dict:
    return section("profiles")


def profile_names() -> list[str]:
    return [name for name in profiles() if not name.startswith("_")]


def project_path(value: str, *, must_exist: bool = False) -> Path:
    """Относительный путь из конфига → абсолютный внутри проекта."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = (PROJECT_ROOT or Path.cwd()) / path
    return path.resolve() if must_exist else path


# --- API ---

def credentials() -> str:
    """Ключ авторизации GigaChat (Authorization key из личного кабинета)."""
    for name in ("GIGACHAT_CREDENTIALS", "GIGACHAT_API_KEY", "GIGACHAT_AUTH_KEY"):
        value = env_value(name)
        if value:
            return value
    api = section("api")
    return str(api.get("credentials") or api.get("api_key") or "")


def scope() -> str:
    api = section("api")
    return str(env_value("GIGACHAT_SCOPE") or api.get("scope") or DEFAULT_SCOPE)


def ca_bundle_file() -> str:
    api = section("api")
    return str(api.get("ca_bundle_file") or "")


def insecure_tls() -> bool:
    """Отключение проверки TLS — только для отладки сети."""
    if env_value("GIGACHAT_INSECURE_TLS").lower() in ("1", "true", "yes"):
        return True
    return bool((section("api") or {}).get("insecure_tls"))


def auth_timeout() -> float:
    return float((section("api") or {}).get("auth_timeout", 30))


def request_timeout() -> float:
    return float((section("api") or {}).get("timeout", 120))


def api_models() -> list[str]:
    api = section("api")
    models = api.get("models")
    return list(models) if isinstance(models, list) and models else list(DEFAULT_MODELS)


def model_aliases() -> dict[str, str]:
    """Короткие имена для :model — чтобы не набирать длинные идентификаторы."""
    return {
        "pro": "GigaChat-3-Pro",
        "ultra": "GigaChat-3-Ultra",
        "fast": "GigaChat-3-Lightning",
        "lite": "GigaChat-2",
        "max": "GigaChat-2-Max",
    }


def resolve_model(name: str) -> str:
    """Короткий алиас (:model pro) → полное имя модели."""
    text = (name or "").strip()
    return model_aliases().get(text.lower(), text)


def set_model(name: str) -> None:
    """Меняет модель на время сессии (:model / --model).

    Заодно пересчитывает лимит контекста: у GigaChat-3-Pro он вдвое меньше,
    чем у остальных моделей, и полоса :context должна это учитывать.
    """
    global MODEL, CONTEXT_LIMIT
    name = resolve_model(name)
    if not name:
        return
    MODEL = name
    _data.setdefault("api", {})["model"] = name
    if (_data.get("api") or {}).get("context_limit") in (None, "", 0, "auto"):
        CONTEXT_LIMIT = context_limit_for(name)


# --- Настройки модели на лету (меняются командами :think / :stream) ---

def max_output_tokens() -> int:
    try:
        return int((section("api") or {}).get("max_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def set_max_output_tokens(value: int) -> None:
    _data.setdefault("api", {})["max_tokens"] = int(value)


def api_top_p() -> float:
    try:
        return float((section("api") or {}).get("top_p") or 0)
    except (TypeError, ValueError):
        return 0.0


def api_repetition_penalty() -> float | None:
    """repetition_penalty GigaChat: 1.0 — нейтрально, >1 — меньше повторов."""
    value = (section("api") or {}).get("repetition_penalty")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def temperature() -> float:
    try:
        return float((section("api") or {}).get("temperature", TEMPERATURE) or 0)
    except (TypeError, ValueError):
        return 0.0


def stream_enabled() -> bool:
    return bool((section("api") or {}).get("stream"))


def set_stream(enabled: bool) -> None:
    _data.setdefault("api", {})["stream"] = bool(enabled)


def stream_summary() -> str:
    return "включён" if stream_enabled() else "выключен"


# --- Агент ---

def agent_setting(name: str, default=None):
    return (section("agent") or {}).get(name, default)


def max_steps() -> int:
    """0 = без ограничений (зацикливание ловит loop_guard)."""
    try:
        return int(agent_setting("max_steps", 0) or 0)
    except (TypeError, ValueError):
        return 0


def api_retries() -> int:
    try:
        return max(1, int(agent_setting("api_retries", 3) or 1))
    except (TypeError, ValueError):
        return 3


def agent_language() -> str:
    return str(agent_setting("language", "русском") or "русском")


def agent_instructions() -> str:
    value = agent_setting("instructions", [])
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(str(item).strip() for item in value if str(item).strip())
    return ""


def loop_guard_settings() -> dict:
    return agent_setting("loop_guard", {}) or {}


def agent_profile() -> str:
    return str(agent_setting("profile", "") or "")


def _apply_profile(name: str) -> None:
    global _active_profile
    if not name:
        _active_profile = None
        return
    found = profiles().get(name)
    if not isinstance(found, dict):
        _active_profile = None
        return
    _active_profile = {
        "name": name,
        "description": found.get("description", name),
        "skills": list(found.get("skills") or []),
        "instructions": list(found.get("instructions") or []),
    }


def set_profile(name: str) -> bool:
    """Переключает профиль. False — такого профиля нет."""
    _apply_profile(name)
    if name and _active_profile is None:
        return False
    _data.setdefault("agent", {})["profile"] = name
    return True


def active_profile() -> dict | None:
    return _active_profile


# --- Инструменты ---

def tools_settings() -> dict:
    return section("tools")


def web_settings() -> dict:
    web = (section("tools") or {}).get("web") or {}
    return {"enabled": bool(web.get("enabled", True)), **web}


def output_settings() -> dict:
    output = (section("tools") or {}).get("output") or {}
    base = {
        "enabled": True,
        "max_chars": 6000,
        "head_lines": 25,
        "tail_lines": 15,
        "keep_files": 40,
        "no_digest": ["read_file", "read_range"],
    }
    base.update(output)
    return base


def search_settings() -> dict:
    search = (section("tools") or {}).get("search") or {}
    base = {"max_results": 60, "context": 0, "max_files": 5000}
    base.update(search)
    return base


def shell_timeout() -> int:
    try:
        return int((section("tools") or {}).get("shell_timeout", 60) or 60)
    except (TypeError, ValueError):
        return 60


def vision_settings() -> dict:
    vision = section("vision") or {}
    base = {"enabled": True, "max_bytes": 8 * 1024 * 1024, "detail": "auto"}
    base.update(vision)
    return base


def snapshots_settings() -> dict:
    snap = section("snapshots") or {}
    return {"max_backups": int(snap.get("max_backups", 50) or 0)}


def lint_settings() -> dict:
    lint = section("lint") or {}
    return {
        "enabled": bool(lint.get("enabled", True)),
        "timeout": int(lint.get("timeout", 30) or 30),
        "rules": list(lint.get("rules") or []),
    }


def vscode_settings() -> dict:
    vs = section("vscode") or {}
    base = {"enabled": True, "auto_open": True, "auto_start": True}
    base.update(vs)
    return base


def mcp_settings() -> dict:
    return section("mcp")


def cache_settings() -> dict:
    return section("cache")


def ask_cache_on_start() -> bool:
    return bool((section("cache") or {}).get("ask_on_start", True))


# --- Каталоги ---

def backup_dir(project_root: Path | None = None) -> Path:
    configured = (paths() or {}).get("backup_dir") or ".agent-cache/backups"
    root = project_root or PROJECT_ROOT
    path = Path(configured)
    return path if path.is_absolute() else (root / path)


def cache_dir(project_root: Path | None = None) -> Path:
    root = project_root or PROJECT_ROOT
    return backup_dir(root).parent


def mcp_config_paths(project_root: Path | None = None) -> list[Path]:
    root = project_root or PROJECT_ROOT
    result = []
    for name in (paths() or {}).get("mcp_config") or ["mcp_config.json"]:
        candidate = Path(name)
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_file():
            result.append(candidate)
    agent_side = agent_home / "mcp_config.json"
    if agent_side.is_file() and agent_side not in result:
        result.append(agent_side)
    return result


def mcp_roots(project_root: Path | None = None) -> list[Path]:
    root = project_root or PROJECT_ROOT
    roots = []
    for item in (mcp_settings() or {}).get("roots") or []:
        path = Path(item)
        roots.append(path if path.is_absolute() else root / path)
    return roots or ([root] if root else [])


def skills_candidates(project_root: Path | None = None) -> list[Path]:
    root = project_root or PROJECT_ROOT
    result = []
    configured = Path((paths() or {}).get("skills_dir") or "skills")
    result.append(configured if configured.is_absolute() else root / configured)
    result.append(AGENT_DIR / "skills")
    return result


def plugins_candidates(project_root: Path | None = None) -> list[Path]:
    root = project_root or PROJECT_ROOT
    result = []
    for name in (paths() or {}).get("plugins_dirs") or []:
        path = Path(name)
        result.append(path if path.is_absolute() else root / path)
        result.append(agent_home / path)
    return result


def variables(project_root: Path | None = None) -> dict:
    """Переменные для подстановки в MCP-конфиги."""
    root = project_root or PROJECT_ROOT
    return {
        "project_root": str(root),
        "agent_home": str(agent_home),
        "python": python_exe(),
    }


# --- Python/интерпретатор ---


def python_exe() -> str:
    return sys.executable or "python"


def python_command(*args: str) -> str:
    return " ".join([python_exe(), *args])


def python_hint() -> str:
    """Подсказка про интерпретатор для инструмента run_shell."""
    return (
        "Запускай Python интерпретатором агента: run_shell("
        f"'{python_exe()}', '-m', 'pytest', '-q') — у него стоят зависимости "
        "проекта."
    )


# --- Сводка ---

def settings_summary() -> str:
    lines = [
        f"base_url:        {BASE_URL}",
        f"модель:          {MODEL}",
        f"scope:           {scope()}",
        f"ключ авторизации: {'задан' if credentials() else 'НЕ ЗАДАН'}",
        f"stream:          {stream_summary()}",
        f"max_tokens:      {max_output_tokens() or 'по умолчанию API'}",
        f"context_limit:   {CONTEXT_LIMIT or 'не задан'}"
        f"{' (по модели)' if context_limit_for(MODEL) == CONTEXT_LIMIT else ''}",
        f"проект:          {PROJECT_ROOT}",
        f"папка агента:    {agent_home}",
    ]
    return "\n".join(lines)


# Совместимость со старым кодом: app_config.API.get("api_key_env")
class _APIConfigView(dict):
    def __getitem__(self, key):
        return super().get(key, "")

    def get(self, key, default=None):
        api = section("api")
        if key == "api_key_env":
            return "GIGACHAT_CREDENTIALS"
        return super().get(key, api.get(key, default))


API = _APIConfigView(api_key_env="GIGACHAT_CREDENTIALS")

# Тихий старт: значения по умолчанию, чтобы имена были доступны до setup().
try:
    if CONFIG_PATH.is_file():
        _api_defaults = (_read_json(CONFIG_PATH).get("api") or {})
        BASE_URL = str(_api_defaults.get("base_url") or BASE_URL).rstrip("/")
        MODEL = str(_api_defaults.get("model") or MODEL)
except Exception:  # pragma: no cover - конфиг может быть битым, ошибку покажет setup()
    pass
