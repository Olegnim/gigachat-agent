"""
GigaChat CLI Agent — помощник по коду для любого стека.

Возможности:
- работа с конкретным проектом (--project-root / -p);
- автоопределение стека проекта (composer.json, package.json, pyproject.toml, ...);
- профили (роли) агента: --profile php / python / frontend или свои из секции
  "profiles" в конфиге;
- правила под проект через навыки (skills) и agent.instructions;
- автолинтер: проверка синтаксиса файла сразу после write_file/edit_file;
- шаги без лимита (agent.max_steps = 0) + loop-guard от зацикливания;
- подтверждение опасных операций;
- мягкое планирование: PLAN.md, одно подтверждение и автопилот (:plan, PLAN_MODE);
- автоснапшоты файлов перед правкой (.agent-cache/backups/);
- MCP-серверы через mcp_config.json;
- возможности GigaChat API: вызов функций (functions/function_call), стриминг
  (api.stream / :stream), изображения (read_image → загрузка файла → attachments),
  лимит ответа (api.max_tokens);
- интерактивный REPL с командами (:help, :tokens, :context, :restore, ...);
- спиннер, цветной вывод, статистика токенов и размера контекста.

Особенности GigaChat API, которые учтены здесь:
  * функции описываются массивом `functions`, режим — `function_call`;
  * результат функции возвращается сообщением role="function" сразу после
    сообщения ассистента с function_call (иначе 422 «every assistant function
    call must have a result in history»);
  * системный промпт — строго первым и в единственном экземпляре;
  * access token живёт 30 минут и обновляется автоматически (см. gigachat_client).

Язык, стек и проверки задаются в скиллах (skills/*/SKILL.md), профилях,
секции "lint" и agent.instructions файла agent.config.json — код агента
под конкретный язык не затачивается.
"""

import argparse
import asyncio
import inspect
import json
import os
import platform
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import config as app_config

# Консоль Windows по умолчанию cp1251 — без этого падают символы ✓/✗ и эмодзи.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

# --- UI: rich (опционально) ---
try:
    from rich.console import Console
    from rich.live import Live
    from rich.markdown import Markdown
    from rich.panel import Panel
    from rich.spinner import Spinner
    from rich.text import Text
    from rich.errors import MarkupError
    HAS_RICH = True
    console = Console()
except ImportError:
    HAS_RICH = False
    console = None
    MarkupError = ValueError

# --- UI: prompt_toolkit (опционально) ---
try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.formatted_text import ANSI
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.patch_stdout import patch_stdout
    HAS_PT = True
except ImportError:
    HAS_PT = False

from config import (
    CONFIG_PATH,
    agent_home,
    backup_dir,
    cache_dir,
    mcp_config_paths,
    mcp_roots,
    plugins_candidates,
    skills_candidates,
    settings_summary,
    variables as config_variables,
    setup as config_setup,
    max_steps as config_max_steps,
    api_retries as config_api_retries,
    web_settings as config_web_settings,
    output_settings as config_output_settings,
    vision_settings as config_vision_settings,
    max_output_tokens as config_max_output_tokens,
    api_top_p as config_api_top_p,
    stream_enabled as config_stream_enabled,
    set_stream as config_set_stream,
    stream_summary as config_stream_summary,
    ask_cache_on_start as config_ask_cache_on_start,
    agent_language as config_agent_language,
    agent_instructions as config_agent_instructions,
    lint_settings as config_lint_settings,
)
from gigachat_client import (
    AuthError, GigaChatClient, GigaChatError, describe_ca, resolve_verify,
)
from mcp_integration import MCPManager, load_mcp_servers
from plugins_loader import PluginLoadResult, load_plugins
from skills_loader import load_skills_for_stack, skills_overview
from tools import (
    DANGEROUS_TOOLS, GIT_TOOLS, PATH_TOOLS, REGISTRY, TOOLS, VISION_TOOLS,
    VSCODE_TOOLS, WEB_TOOLS,
)
from tools import digest as digest_tools
from tools import linter
from tools import loop_guard
from tools.cache import cache_overview, clear_cache, format_overview, human_size
from tools.filesystem import project_outline
from tools.snapshot import (
    list_snapshots, restore as restore_snapshot, set_project_root as snapshot_set_root,
    snapshot_file,
)
from tools.stack import describe_project, detect_tags, stack_summary

AGENT_NAME = "GigaChat Agent"
AGENT_VERSION = "1.0.0"


# ---------- UI-хелперы ----------

_TAG_RE = re.compile(r"\[/?[a-zA-Z0-9_# .]+\]")


def _strip_tags(text: str) -> str:
    return _TAG_RE.sub("", text)


def ui_print(text: str, style: str = "") -> None:
    if console:
        if style == "markdown":
            console.print(Markdown(text))
        elif style:
            # Text, а не markup-строка: в тексте модели/ошибки могут быть
            # квадратные скобки — их нельзя разбирать как разметку.
            console.print(Text(text, style=style))
        else:
            console.print(text)
    else:
        print(_strip_tags(text))


def ui_info(text: str) -> None:
    ui_print(f"· {text}", style="dim")


def ui_error(text: str) -> None:
    ui_print(f"[!] {text}", style="bold red")


def ui_tool_call(name: str, args: dict) -> None:
    preview = ", ".join(
        f"{key}={str(value)[:60]}{'...' if len(str(value)) > 60 else ''}"
        for key, value in args.items()
    )
    ui_print(f"→ {name}({preview})", style="cyan")


def ui_tool_result(name: str, result: str) -> None:
    text = (result or "").strip()
    preview = text.splitlines()[0] if text else "(пусто)"
    if len(preview) > 100:
        preview = preview[:100] + "..."
    ok = not text.startswith("ERROR") and not text.startswith("EXIT")
    ui_print(f"  {'✓' if ok else '✗'} {preview}",
             style="dim green" if ok else "yellow")


def fmt_num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def ui_status(status_line: str) -> None:
    if not console:
        print(_strip_tags(status_line))
        return
    try:
        console.print(Text.from_markup(status_line, style="dim"))
    except MarkupError:
        console.print(Text(_strip_tags(status_line), style="dim"))


def _ask(prompt: str) -> str:
    """Безопасный input(): без stdin (пайп, CI) возвращает пустую строку."""
    try:
        return input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


# ---------- Глобальные переменные ----------

client: GigaChatClient | None = None
SESSION_ID: str | None = None

PROJECT_ROOT = Path.cwd()
CONFIRM_MODE = True

# Мягкий режим планирования:
#   auto     — по умолчанию: агент сам решает, спрашивает «планировать или сразу?»;
#   planning — только план: правки файлов запрещены, кроме PLAN.md;
#   run      — план утверждён: автопилот без подтверждений;
#   off      — без планирования.
PLAN_MODE = "auto"
PLAN_FILE = "PLAN.md"
CONFIRM_BEFORE_PLAN = True

# Инструменты, требующие подтверждения пользователя.
DANGEROUS_TOOLS = set(DANGEROUS_TOOLS)
SNAPSHOT_TOOLS = {"write_file", "edit_file"}
WRITE_TOOLS = {"write_file", "edit_file", "move_file", "create_directory", "delete_file"}

mcp_manager: MCPManager | None = None
PLUGINS: PluginLoadResult | None = None

TOKEN_STATS = {
    "prompt": 0,
    "completion": 0,
    "total": 0,
    "cached": 0,
    "requests": 0,
}

CONTEXT_SIZE = 0
ASK_CACHE_ON_START = True
# Сколько символов результата инструмента уходит в контекст.
TOOL_RESULT_LIMIT = 8000
LOG_PATH: Path | None = None

# Пути, когда-либо прочитанные как изображения (для read_image).
_IMAGES: dict[str, str] = {}
# file_id загруженных изображений, ожидающих отправки вложениями.
_pending_images: list[str] = []


# ---------- Вспомогательные функции ----------

def _nfc_casefold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _match_existing(path: Path, root: Path) -> Path:
    """Фактический путь на диске с поправкой на NFC и регистр файловой системы."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return path
    current = root
    for part in relative.parts:
        candidate = current / part
        if candidate.exists():
            current = candidate
            continue
        try:
            entries = list(current.iterdir())
        except OSError:
            return path
        key = _nfc_casefold(part)
        match = next((entry for entry in entries if _nfc_casefold(entry.name) == key),
                     None)
        if match is None:
            return path
        current = match
    return current


def safe_path(path: str) -> Path:
    """Путь внутри проекта; выход за его пределы — ошибка."""
    root = PROJECT_ROOT.resolve()
    candidate = (Path(path) if Path(path).is_absolute() else root / path).resolve()
    if candidate != root and not candidate.is_relative_to(root):
        raise ValueError(f"Путь вне проекта запрещён: {path}")
    if not candidate.exists():
        candidate = _match_existing(candidate, root)
    return candidate


def confirm(tool_name: str, args: dict) -> bool:
    global CONFIRM_MODE
    if not CONFIRM_MODE:
        return True

    if console:
        body = "\n".join(f"[yellow]{key}[/yellow]: {str(value)[:300]}"
                         for key, value in args.items())
        console.print()
        console.print(Panel(body, title=f"[bold red]{tool_name}[/bold red]",
                            border_style="red"))
    else:
        print(f"\n[!] {tool_name}")
        for key, value in args.items():
            print(f"    {key}: {str(value)[:300]}")

    answer = _ask("Выполнить? (y/n/a=all): ")
    if answer == "a":
        CONFIRM_MODE = False
        return True
    return answer == "y"


def plan_progress() -> tuple[int, int]:
    path = PROJECT_ROOT / PLAN_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return (0, 0)
    done = len(re.findall(r"^\s*[-*]\s*\[[xX]\]", text, re.MULTILINE))
    total = done + len(re.findall(r"^\s*[-*]\s*\[ \]", text, re.MULTILINE))
    return (done, total)


def _is_plan_file(args: dict) -> bool:
    return Path(str(args.get("path") or "")).name.lower() == PLAN_FILE.lower()


def plan_guard(name: str, args: dict) -> str:
    if PLAN_MODE != "planning" or name not in WRITE_TOOLS or _is_plan_file(args):
        return ""
    return (
        "ERROR: режим планирования — правки файлов запрещены до утверждения "
        f"плана ({PLAN_FILE} можно писать всегда). Составь план и попроси "
        "подтверждение: пользователь вводит :plan approve."
    )


def make_snapshot(tool_name: str, args: dict) -> None:
    if tool_name not in SNAPSHOT_TOOLS:
        return
    path = args.get("path")
    if not path:
        return
    try:
        saved = snapshot_file(path)
        if saved:
            ui_info(f"снапшот: {saved}")
    except Exception as exc:
        ui_info(f"снапшот пропущен ({type(exc).__name__}): {exc}")


def _as_text_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(item) for item in value if str(item).strip()]


def _skill_tags() -> set[str]:
    try:
        return detect_tags(PROJECT_ROOT)
    except Exception:
        return set()


def project_skills_map() -> dict[str, str]:
    """Навыки для промпта: по профилю (если задан) или по тегам стека."""
    profile = app_config.active_profile()
    only = set(profile.get("skills") or []) if profile else None
    tags = set() if only else _skill_tags()

    merged: dict[str, str] = {}
    for path in skills_candidates(PROJECT_ROOT):
        for name, content in load_skills_for_stack(path, tags, only=only).items():
            merged.setdefault(name, content)
    return merged


def load_project_skills() -> str:
    return "\n\n".join(f"### Skill: {name}\n{content}"
                       for name, content in project_skills_map().items())


def _lint_has_python() -> bool:
    for rule in config_lint_settings().get("rules") or []:
        extensions = rule.get("ext") or []
        if isinstance(extensions, str):
            extensions = [extensions]
        if any(str(ext).lower() == ".py" for ext in extensions):
            return True
    return False


def _tool_examples() -> str:
    examples = []
    for rule in config_lint_settings().get("rules") or []:
        command = str(rule.get("command") or "")
        if "{file}" in command:
            extensions = ", ".join(rule.get("ext") or [])
            examples.append(f"  {extensions}: {command}")
    return "\n".join(examples)


def _shell_hint() -> str:
    if os.name == "nt":
        return (
            "Windows. shell — cmd.exe:\n"
            '- разделитель команд: && ; несколько: cmd /c "a && b"\n'
            "- PowerShell вызывайте явно: powershell -NoProfile -Command \"...\""
        )
    return "POSIX shell: /bin/sh. Разделитель команд: &&"


def build_system_prompt() -> str:
    """Системный промпт: стек, дерево, инструменты, правила, навыки."""
    skills = load_project_skills()
    language = config_agent_language()

    try:
        tree = project_outline(PROJECT_ROOT, depth=2)
    except Exception:
        tree = "(не удалось получить структуру проекта)"

    try:
        stack = stack_summary(PROJECT_ROOT)
        project_info = describe_project(PROJECT_ROOT)
    except Exception:
        stack = "не определён"
        project_info = ""

    mcp_info = ""
    if mcp_manager and mcp_manager.get_tools():
        names = ", ".join(sorted(mcp_manager.server_names()))
        mcp_info = f"\nТакже подключены MCP-серверы: {names}."

    snapshot_info = (
        f"\nПеред каждой правкой файла (write_file, edit_file) автоматически "
        f"создаётся снапшот в {backup_dir(PROJECT_ROOT)}. Откат — команда :restore."
    )

    web_info = ""
    if config_web_settings().get("enabled", True):
        web_info = ("\n- искать в интернете (fetch_url) — для проверки версий, "
                    "синтаксиса библиотек и текстов ошибок;")

    vision_info = ""
    if config_vision_settings().get("enabled", True):
        vision_info = ("\n- смотреть изображения и скриншоты (read_image): "
                       "по картинке можно разобрать UI, график или текст;")

    lint_info = ""
    lint_hints = ""
    if linter.lint_enabled():
        rules = linter.describe_rules()
        lint_info = ("\nПосле каждой правки файла автолинт сам проверяет синтаксис — "
                     "прочитай его результат и исправь ошибку, если проверка не прошла.")
        if rules:
            lint_hints = ("\n\nНастроенные проверки (автолинт, запускаются автоматически):\n"
                          + "\n".join(rules)
                          + "\nВручную те же команды:\n" + _tool_examples())

    extra = config_agent_instructions()
    extra_block = f"\n\nДополнительные правила проекта:\n{extra}" if extra else ""

    if PLAN_MODE == "planning":
        plan_state = (f"\nТекущий режим: ПЛАНИРОВАНИЕ. Правки других файлов "
                      f"заблокированы (писать можно только {PLAN_FILE}) — исследуй "
                      "код, составь план и жди подтверждения: :plan approve.")
    elif PLAN_MODE == "run":
        done, total = plan_progress()
        progress = f" Выполнено {done} из {total}." if total else ""
        plan_state = ("\nТекущий режим: АВТОПИЛОТ. План утверждён, подтверждения "
                      "выключены — иди по шагам плана без остановок, отмечай "
                      f"прогресс в {PLAN_FILE} (`- [x] ID`), в конце дай резюме."
                      f"{progress}")
    elif PLAN_MODE == "off":
        plan_state = ("\nТекущий режим: Планирование выключено — выполняй задачи "
                      f"сразу, {PLAN_FILE} не заводи (:plan auto — вернуть решение агенту).")
    else:
        plan_state = ("\nТекущий режим: АВТО (по умолчанию). Мелкую задачу "
                      "выполняй сразу. Если задача крупная (несколько файлов или "
                      "шагов) — задай один короткий вопрос в конце ответа: "
                      "«Планировать (сначала план в PLAN.md) или выполнить сразу?» — "
                      "и действуй по ответу.")

    plan_block = f"""
Планирование (мягкий режим):
- Мелкую задачу (одна правка, ясная цель) выполняй сразу, без плана.
- Нетривиальную задачу начинай с плана:
  1) если цель размыта — задай только те вопросы, что меняют структуру плана;
  2) составь план и сохрани его в {PLAN_FILE}: у задачи ID, depends_on,
     наблюдаемое поведение и критерий приёмки; если в проекте есть тесты,
     шаг «написать/обновить тесты» идёт ДО реализации;
  3) дождись ОДНОГО подтверждения: пользователь вводит :plan approve;
  4) после подтверждения — автопилот: выполняй задачи по порядку depends_on,
     отмечая шаги в {PLAN_FILE} (`- [x] ID`). После каждого шага — линтер и
     узкие тесты; в конце — широкие тесты и короткое резюме.{plan_state}
"""

    python_info = ""
    if _lint_has_python() or "python" in stack.lower():
        python_info = f"\n\n{app_config.python_hint()}"

    profile = app_config.active_profile()
    profile_info = ""
    profile_block = ""
    if profile:
        skills_list = ", ".join(profile["skills"]) or "—"
        profile_info = f"\nПрофиль: {profile['description']} (навыки: {skills_list})."
        profile_block = (f"\n\nАктивный профиль: {profile['description']} "
                         f"({profile['name']}).\nРаботай в рамках этого профиля.")
        if profile["instructions"]:
            profile_block += "\n" + "\n".join(f"- {line}"
                                              for line in profile["instructions"])

    out_limit = int(config_output_settings().get("max_chars") or 6000)
    economy_block = f"""
Экономия контекста:
- Инструменты возвращают выжимку: ~{out_limit} символов на результат.
  Большие выводы сохраняются в .agent-cache/output/ — читай точечно:
  read_range("путь", start, end) или search_code(шаблон, ".agent-cache/output").
- Не читай файл целиком, чтобы найти функцию: file_outline(path) → read_symbol.
- Не вываливай дерево проекта: find_files("**/*.py") или project_map(depth=2).
- Сравнивай файлы через diff_files(a, b).
- Shell-команды делай «тихими»: pytest -q, git log -5, git diff --stat.
"""

    return f"""Ты CLI-агент для написания и правки кода (модель: {app_config.MODEL}).
Ты работаешь с проектом в директории: {PROJECT_ROOT}
Система: {platform.system()} {platform.release()}
Настройки: {CONFIG_PATH} (команда :config показывает значения).
Определённый стек проекта: {stack}

{project_info}

Структура проекта (до 2 уровней; полный список — list_dir / project_map):
{tree}

Твои возможности:
- читать, писать и точечно редактировать файлы;
- искать по коду: grep, search_code, file_outline, read_symbol;
- сравнивать файлы (diff_files), искать файлы по маске (find_files);
- запускать shell-команды (тесты, сборка, линтеры);
- смотреть состояние репозитория: git_status, git_diff, git_log;{web_info}{vision_info}
- использовать инструменты MCP-серверов, если они подключены;
- следовать правилам навыков (skills) ниже.
{mcp_info}{snapshot_info}{lint_info}{python_info}

Как решать типовые задачи:

- Перед правкой файла всегда сначала прочитай его (read_file / read_range).
- Небольшая правка — edit_file; новый файл или полная перезапись — write_file.
- Заменить во всех местах: edit_file(path=..., old_text=..., new_text=..., replace_all=true)
- Понять устройство файла: file_outline("путь"), затем read_symbol("имя", "путь").
- Что уже изменено: git_status(), затем git_diff(path="src/File.php").{lint_hints}

{economy_block}{plan_block}

Правила:
- Отвечай кратко, на {language}.
- Меняй только то, что нужно для задачи: минимальный диф, без переформатирования
  чужих участков.
- Не оставляй отладочный код (var_dump, print_r, console.log, print, dd) в правках.
- Все пути — относительно корня проекта, без ведущего слэша.
- Когда задача выполнена — дай короткое резюме изменений.

Оболочка:
{_shell_hint()}{extra_block}

Правила для фоновых процессов:
- НЕ запускай долгоживущие серверы через run_shell — команда не завершится.
- Для проверки локального сервера используй короткую команду с таймаутом.

Навыки проекта:
{skills or "(навыки не найдены)"}{profile_block}
"""


# ---------- Плагины ----------

def _load_plugins() -> None:
    global PLUGINS
    PLUGINS = load_plugins(plugins_candidates(PROJECT_ROOT))
    for schema in PLUGINS.tools:
        name = schema["name"]
        handler = PLUGINS.handlers.get(name)
        if not handler or name in REGISTRY:
            continue
        REGISTRY[name] = handler
        TOOLS.append(schema)
        PATH_TOOLS.add(name)
        if name in PLUGINS.dangerous:
            DANGEROUS_TOOLS.add(name)
    for error in PLUGINS.errors:
        ui_error(f"плагин: {error}")


def build_tools_list() -> list[dict]:
    """Инструменты для API: встроенные + плагины + MCP, без неприменимых."""
    all_tools = list(TOOLS)
    if mcp_manager:
        all_tools += mcp_manager.get_tools()

    web_on = bool(config_web_settings().get("enabled", True))
    git_on = (PROJECT_ROOT / ".git").exists()
    vision_on = bool(config_vision_settings().get("enabled", True))

    seen: set[str] = set()
    result: list[dict] = []
    for tool in all_tools:
        name = tool.get("name")
        if not name or name in seen:
            continue
        if not web_on and name in WEB_TOOLS:
            continue
        if not git_on and name in GIT_TOOLS:
            continue
        if not vision_on and name in VISION_TOOLS:
            continue
        seen.add(name)
        result.append({
            "name": name,
            "description": tool.get("description", name),
            "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
        })
    return result


# ---------- Лог сессии ----------

def _open_session_log() -> None:
    global LOG_PATH
    try:
        logs = cache_dir(PROJECT_ROOT) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        LOG_PATH = logs / f"session-{datetime.now():%Y-%m-%d-%H%M%S}.log"
        log_line("session", f"agent start, project={PROJECT_ROOT}, "
                            f"model={app_config.MODEL}, base_url={app_config.BASE_URL}")
    except OSError:
        LOG_PATH = None


def log_line(kind: str, text: str) -> None:
    if not LOG_PATH:
        return
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"[{datetime.now():%H:%M:%S}] {kind}: {text}\n")
    except OSError:
        pass


# ---------- Изображения (GigaChat attachments) ----------

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff"}


def read_image_to_attachment(path: str) -> str:
    """Загружает картинку в хранилище GigaChat и возвращает file_id.

    GigaChat принимает изображения не как inline base64, а как идентификатор
    файла в массиве `attachments` сообщения. Поэтому файл сначала уходит
    в POST /files; ссылка на file_id запоминается для следующего шага.
    """
    if not config_vision_settings().get("enabled", True):
        return "ERROR: передача изображений выключена (vision.enabled=false)"
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    suffix = target.suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        return (f"ERROR: {path} — не изображение "
                f"(ожидается {', '.join(sorted(IMAGE_SUFFIXES))})")
    max_bytes = int(config_vision_settings().get("max_bytes") or 8 * 1024 * 1024)
    size = target.stat().st_size
    if size > max_bytes:
        return (f"ERROR: изображение слишком большое "
                f"({human_size(size)} > {human_size(max_bytes)})")
    try:
        file_id = _get_client().upload_image(str(target))
    except GigaChatError as exc:
        return f"ERROR: загрузка изображения: {exc}"
    _IMAGES[file_id] = path
    if file_id not in _pending_images:
        _pending_images.append(file_id)
    return f"OK: изображение {path} загружено в GigaChat (file_id={file_id})"


# ---------- Выполнение инструментов ----------

def _auto_open_in_vscode(name: str, args: dict, result: str) -> str:
    """Заглушка моста VS Code: расширения в этой сборке нет."""
    return result


async def execute_tool(name: str, args: dict) -> str:
    """Выполняет инструмент (с проверками путей, снапшотами и подтверждением).

    Возвращает текст результата и, если нужно, приложенные изображения.
    """
    if name == "read_image":
        return read_image_to_attachment(args.get("path", ""))

    if name in REGISTRY:
        if name in PATH_TOOLS:
            # Инструмент без аргумента path — подставляем корень проекта.
            # Плагины не обязаны иметь path: подставляем только если он
            # вообще есть в сигнатуре функции.
            try:
                signature = inspect.signature(REGISTRY[name])
                accepts_path = "path" in signature.parameters or any(
                    parameter.kind is inspect.Parameter.VAR_KEYWORD
                    for parameter in signature.parameters.values()
                )
            except (TypeError, ValueError):
                accepts_path = True
            if accepts_path:
                args.setdefault("path", str(PROJECT_ROOT))
        if "path" in args:
            try:
                args["path"] = str(safe_path(args["path"]))
            except ValueError as exc:
                return f"ERROR: {exc}"
        for key in ("path_a", "path_b", "source", "destination"):
            if args.get(key):
                try:
                    args[key] = str(safe_path(args[key]))
                except ValueError as exc:
                    return f"ERROR: {exc}"

        make_snapshot(name, args)

        blocked = plan_guard(name, args)
        if blocked:
            return blocked

        if name in DANGEROUS_TOOLS and not confirm(name, args):
            return "Пользователь отклонил выполнение."

        try:
            result = REGISTRY[name](**args)
        except TypeError as exc:
            return f"ERROR: неверные аргументы {name}: {exc}"
        except Exception as exc:
            return f"ERROR: {type(exc).__name__}: {exc}"

        result = str(result)
        result = digest_tools.compress_result(name, result, args)
        result = linter.lint_result(name, args, result)
        return _auto_open_in_vscode(name, args, result)

    if mcp_manager and mcp_manager.has_tool(name):
        if name in DANGEROUS_TOOLS and not confirm(name, args):
            return "Пользователь отклонил выполнение."
        blocked = plan_guard(name, args)
        if blocked:
            return blocked
        result = await mcp_manager.call_tool(name, args)
        return digest_tools.compress_result(name, str(result), args)

    return f"ERROR: неизвестный инструмент {name}"


# ---------- Вызов модели ----------

def _update_stats(usage) -> None:
    global CONTEXT_SIZE
    if not usage:
        return
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    total = int(usage.get("total_tokens") or (prompt + completion))
    cached = int(usage.get("precached_prompt_tokens") or 0)

    TOKEN_STATS["prompt"] += prompt
    TOKEN_STATS["completion"] += completion
    TOKEN_STATS["total"] += total
    TOKEN_STATS["cached"] += cached
    TOKEN_STATS["requests"] += 1
    CONTEXT_SIZE = prompt


def _context_bar() -> str:
    limit = app_config.CONTEXT_LIMIT or 0
    if limit <= 0:
        return f"контекст: {fmt_num(CONTEXT_SIZE)} токенов"
    percent = min(100, int(CONTEXT_SIZE * 100 / limit))
    filled = min(20, int(round(percent * 20 / 100)))
    if percent > 0 and filled == 0:
        filled = 1
    bar = "█" * filled + "░" * (20 - filled)
    color = "green"
    if percent > 80:
        color = "red"
    elif percent > 60:
        color = "yellow"
    return (f"контекст: [{color}]{bar}[/{color}] "
            f"{fmt_num(CONTEXT_SIZE)}/{fmt_num(limit)} ({percent}%)")


def _session_stats() -> str:
    stats = TOKEN_STATS
    if stats["requests"] == 0:
        return "токенов пока не потрачено"
    return (f"[bold]сессия:[/bold] {stats['requests']} зап. | "
            f"prompt: {fmt_num(stats['prompt'])} | "
            f"completion: {fmt_num(stats['completion'])} | "
            f"total: {fmt_num(stats['total'])}")


def _cache_stats() -> str:
    if TOKEN_STATS["cached"]:
        return f"из кэша GigaChat: {fmt_num(TOKEN_STATS['cached'])} токенов"
    return ""


def print_stats(full: bool = False) -> None:
    ui_status(_context_bar())
    if full:
        stats = TOKEN_STATS
        ui_print(f"""[bold]Статистика сессии[/bold]
  запросов:        {stats['requests']}
  prompt:          {fmt_num(stats['prompt'])}
  completion:      {fmt_num(stats['completion'])}
  total:           {fmt_num(stats['total'])}
  из кэша модели:  {fmt_num(stats['cached'])}""")
        return
    ui_status(_session_stats())
    extra = _cache_stats()
    if extra:
        ui_status(extra)


def _request_params(messages: list, all_tools: list) -> dict:
    """Параметры запроса к GigaChat с учётом настроек проекта."""
    params: dict = {
        "messages": messages,
        "functions": all_tools,
        "function_call": "auto",
        "temperature": app_config.temperature(),
        "session_id": SESSION_ID,
        "model": app_config.MODEL,
    }
    max_tokens = config_max_output_tokens()
    if max_tokens > 0:
        params["max_tokens"] = max_tokens
    top_p = config_api_top_p()
    if top_p:
        # top_p принимается в диапазоне 0..1 включительно.
        params["top_p"] = min(1.0, max(0.0, top_p))
    penalty = app_config.api_repetition_penalty()
    if penalty:
        params["repetition_penalty"] = penalty
    return params


def _api_request(messages: list, all_tools: list):
    """Один запрос к GigaChat. Со спиннером, если есть rich."""
    get_client = _get_client()
    params = _request_params(messages, all_tools)
    if config_stream_enabled():
        return _stream_request(get_client, params)

    if console:
        spinner = Spinner("dots", text=Text(f" {app_config.MODEL} думает...",
                                            style="dim"))
        with Live(spinner, console=console, refresh_per_second=10, transient=True):
            return get_client.chat(**params)
    print(f"... {app_config.MODEL} думает", end="", flush=True)
    try:
        return get_client.chat(**params)
    finally:
        print("\r", end="")


def _stream_write(text: str, style: str = "") -> None:
    if console:
        renderable = Text(text, style=style) if style else text
        console.print(renderable, end="", highlight=False, markup=bool(style),
                      soft_wrap=True)
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def _stream_request(get_client, params: dict):
    """Стриминговый запрос: печатает ответ по ходу генерации."""
    answer_started = False
    result = None
    for kind, payload in get_client.stream(**params):
        if kind == "delta":
            if not answer_started:
                answer_started = True
            _stream_write(payload)
        elif kind == "done":
            result = payload
    if result is None:
        raise GigaChatError("Поток завершился без итогового ответа")
    if answer_started:
        print()
    result.streamed = True
    return result


def _assistant_message(result) -> dict:
    """Сообщение ассистента для истории — сразу в формате GigaChat.

    GigaChat требует, чтобы вызов функции имел результат в истории, а также
    чтобы `functions_state_id` переносился в историю (иначе 422 «every
    assistant function call must have a result in history»).

    `function_call.arguments` приводится к JSON-ОБЪЕКТУ прямо здесь: клиент
    отдаёт строку (как OpenAI), а GigaChat принимает только объект и на строку
    отвечает 400 «Your request contains invalid JSON syntax». Нормализация
    в одном месте (sanitize_messages всё равно подстрахует) — так историю
    можно читать и сравнивать без сюрпризов.
    """
    history: dict = {"role": "assistant", "content": result.content or ""}
    if result.function_call:
        arguments = result.function_call.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        history["function_call"] = {
            "name": result.function_call.get("name", ""),
            "arguments": arguments,
        }
    if result.functions_state_id:
        history["functions_state_id"] = result.functions_state_id
    return history


async def _call_model(messages: list, all_tools: list):
    """Запрос к GigaChat с повторами при сетевых ошибках/429."""
    attempts = max(1, config_api_retries())
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            return _api_request(messages, all_tools)
        except AuthError as exc:
            ui_error(str(exc))
            log_line("auth-error", str(exc))
            return None
        except Exception as exc:
            last_error = exc
            if attempt == attempts or not _is_retryable(exc):
                break
            delay = 2 ** (attempt - 1)
            ui_info(f"API-сбой ({type(exc).__name__}), повтор "
                    f"{attempt}/{attempts - 1} через {delay} с")
            await asyncio.sleep(delay)

    ui_error(f"API: {type(last_error).__name__}: {last_error}")
    log_line("api-error", f"{type(last_error).__name__}: {last_error}")
    return None


def _is_retryable(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    if status in (408, 409, 429):
        return True
    if isinstance(status, int) and 500 <= status < 600:
        return True
    text = str(error).lower()
    return any(word in text for word in ("timeout", "timed out", "connection",
                                         "network", "temporarily"))


async def _run_loop(messages: list) -> None:
    all_tools = build_tools_list()
    max_steps = config_max_steps()
    guard = loop_guard.default_guard(app_config.loop_guard_settings())
    step = 0

    while True:
        step += 1
        if max_steps > 0 and step > max_steps:
            ui_error(
                f"Достигнут лимит шагов ({max_steps}) — останавливаюсь. "
                "Уточните задачу или уберите лимит: agent.max_steps = 0 "
                "в agent.config.json."
            )
            log_line("limit", f"max_steps={max_steps} reached")
            return

        result = await _call_model(messages, all_tools)
        if result is None:
            return

        _update_stats(result.usage)

        finish = result.finish_reason
        if finish == "length":
            ui_info("ответ обрезан по лимиту токенов (finish_reason=length) — "
                    "увеличь api.max_tokens или разбей задачу на части")
            log_line("api", "finish_reason=length")
        elif finish == "blacklist":
            ui_info("запрос отклонён тематическими ограничениями GigaChat "
                    "(finish_reason=blacklist)")
            log_line("api", "finish_reason=blacklist")
        elif finish == "error":
            ui_info("модель вернула невалидные аргументы функции "
                    "(finish_reason=error)")
            log_line("api", "finish_reason=error")

        if not result.has_function_call:
            print()
            if getattr(result, "streamed", False):
                if not result.content:
                    ui_print("(пустой ответ)")
            else:
                ui_print(result.content or "(пустой ответ)", style="markdown")
            log_line("assistant", (result.content or "")[:1000].replace("\n", " "))
            print()
            print_stats()
            print()
            return

        # --- Модель вызвала функцию ---
        function_call = result.function_call or {}
        name = function_call.get("name") or ""
        raw_args = function_call.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            if not isinstance(args, dict):
                args = {}
        except json.JSONDecodeError:
            args = {}

        messages.append(_assistant_message(result))

        ui_tool_call(name, args)
        log_line("tool", f"{name}({json.dumps(args, ensure_ascii=False)[:500]})")

        try:
            tool_result = await execute_tool(name, args)
        except ValueError as exc:
            tool_result = f"ERROR: {exc}"

        ui_tool_result(name, tool_result)
        log_line("result", str(tool_result)[:1000].replace("\n", " "))

        content = digest_tools.compress_result(name, str(tool_result), args)
        if len(content) > TOOL_RESULT_LIMIT:
            content = content[:TOOL_RESULT_LIMIT] + (
                f"\n\n[... результат обрезан: показано {TOOL_RESULT_LIMIT} "
                f"из {len(content)} символов. Сузь запрос.]")

        # Роль function обязательна (иначе 422 «every assistant function call
        # must have a result in history»), а её content GigaChat парсит как
        # JSON-объект: «invalid function result ... JSON parse error».
        # Поэтому результат функции всегда оборачивается в {"result": ...}.
        messages.append({
            "role": "function",
            "name": name,
            "content": json.dumps({"result": content}, ensure_ascii=False),
        })

        # Изображения из read_image идут вложениями следующего user-сообщения:
        # GigaChat ждёт идентификаторы файлов в `attachments`, а не base64.
        if name == "read_image" and _pending_images:
            messages.append({
                "role": "user",
                "content": "Изображения для анализа (приложены к сообщению):",
                "attachments": list(_pending_images),
            })
            log_line("vision", f"{len(_pending_images)} attachment(s) sent")
            _pending_images.clear()

        state = guard.observe(name, args, str(tool_result))
        if state == loop_guard.STOP:
            print()
            ui_error(guard.message(name, args))
            log_line("loop-guard", f"stop: {loop_guard.describe_call(name, args)}")
            print()
            return
        if state == loop_guard.WARN:
            ui_info("Похоже на цикл — прошу модель сменить подход.")
            log_line("loop-guard", f"warn: {loop_guard.describe_call(name, args)}")
            # Предупреждение идёт обычным сообщением пользователя.
            messages.append({"role": "user", "content": guard.warning(name, args)})


# ---------- Команды REPL ----------

def cmd_help() -> None:
    ui_print("""[bold]Команды:[/bold]
  [cyan]:help[/cyan]              — эта справка
  [cyan]:clear[/cyan]             — очистить историю диалога
  [cyan]:tokens[/cyan]            — статистика токенов за сессию
  [cyan]:context[/cyan]           — размер текущего контекста
  [cyan]:tools[/cyan]             — доступные инструменты
  [cyan]:lint [файл][/cyan]       — прогнать автолинт
  [cyan]:profile [имя][/cyan]     — показать/сменить профиль
  [cyan]:profiles[/cyan]          — список профилей (ролей)
  [cyan]:model [имя][/cyan]       — показать/сменить модель GigaChat
  [cyan]:model list[/cyan]        — модели из конфига и доступные по API
  [cyan]:stream [on|off][/cyan]   — стриминг ответа
  [cyan]:skills[/cyan]            — загруженные навыки
  [cyan]:mcp[/cyan]               — статус MCP-серверов
  [cyan]:snapshots[/cyan]         — список снапшотов
  [cyan]:restore[/cyan]           — восстановить последний снапшот
  [cyan]:auto[/cyan]              — переключить режим подтверждений
  [cyan]:plan [on|approve|off|auto][/cyan] — планирование
  [cyan]:project[/cyan]           — показать корень проекта
  [cyan]:cache[/cyan]             — объём кэша и очистка
  [cyan]:log[/cyan]               — путь к логу сессии
  [cyan]:doctor[/cyan]            — диагностика
  [cyan]:config[/cyan]            — настройки
  [cyan]:exit[/cyan]              — выход
""")


def cmd_log() -> None:
    if LOG_PATH:
        ui_info(f"Лог сессии: {LOG_PATH}")
    else:
        ui_info("Лог сессии недоступен.")


def cmd_cache(force: bool = False) -> None:
    cache = cache_dir(PROJECT_ROOT)
    ui_print("[bold]Кэш агента[/bold]")
    for line in cache_overview(cache).splitlines():
        ui_print(f"  {line}")
    has_content = any(cache.glob("*")) if cache.is_dir() else False
    if not has_content:
        ui_info("Кэш пуст — очищать нечего.")
        return
    if not force:
        if _ask("Очистить кэш (снапшоты, логи, вывод)? (y/n): ") != "y":
            ui_info("Оставлено без изменений.")
            return
    ui_print(clear_cache(cache), style="green")


def maybe_ask_cache_clear() -> None:
    if not config_ask_cache_on_start():
        return
    cache = cache_dir(PROJECT_ROOT)
    if not cache.is_dir() or not any(cache.glob("*")):
        return
    ui_print(f"[bold]Кэш проекта[/bold]: {format_overview(cache)}", style="dim")
    if _ask("Очистить кэш перед началом работы? ([Enter] — оставить, y — очистить): ") == "y":
        ui_print(clear_cache(cache), style="green")
    else:
        ui_info("Кэш оставлен. Очистить: :cache.")


def cmd_tokens() -> None:
    if TOKEN_STATS["requests"] == 0:
        ui_info("Пока не было запросов к API.")
        return
    print_stats(full=True)


def cmd_context() -> None:
    ui_print(_context_bar())
    limit = app_config.CONTEXT_LIMIT or 0
    if limit > 0:
        left = max(0, limit - CONTEXT_SIZE)
        ui_info(f"Свободно в контексте: {fmt_num(left)} токенов")
        if CONTEXT_SIZE > limit * 0.8:
            ui_print("[yellow]Контекст почти заполнен. Рекомендую :clear.[/yellow]")


def cmd_tools() -> None:
    all_tools = build_tools_list()
    builtin = [tool["name"] for tool in all_tools if "__" not in tool["name"]]
    remote = [tool["name"] for tool in all_tools if "__" in tool["name"]]

    ui_print(f"[bold]Встроенные ({len(builtin)}):[/bold]")
    for name in builtin:
        ui_print(f"  · {name}", style="cyan")
    if remote:
        ui_print(f"[bold]MCP ({len(remote)}):[/bold]")
        for name in remote:
            ui_print(f"  · {name}", style="magenta")


def cmd_lint(arg: str = "") -> None:
    raw = (arg or "").strip()
    if not raw:
        ui_error("Использование: :lint путь/к/файлу")
        rules = linter.describe_rules()
        if rules:
            ui_info("Настроенные проверки:")
            for line in rules:
                ui_print(f"  {line}", style="dim")
        else:
            ui_info("Правила автолинта не заданы (секция lint).")
        return
    try:
        target = safe_path(raw)
    except ValueError as exc:
        ui_error(str(exc))
        return
    if not target.is_file():
        ui_error(f"Файл не найден: {raw}")
        return
    error = linter.run_lint(target)
    if not error:
        ui_print(f"{raw}: OK", style="green")
    else:
        ui_print(f"{raw}: ошибка проверки\n{error}", style="yellow")


def cmd_skills() -> None:
    profile = app_config.active_profile()
    if profile:
        ui_info(f"Профиль: {profile['name']} — {profile['description']} "
                f"(навыки: {', '.join(profile['skills']) or '—'})")
    skills = project_skills_map()
    if not skills:
        ui_info("Навыки не найдены.")
        available = skills_overview(skills_candidates(PROJECT_ROOT))
        if available:
            ui_info("Доступные навыки в папке skills/: " + ", ".join(available))
        return
    ui_print(f"[bold]Загружены навыки ({len(skills)}):[/bold]")
    for name, content in skills.items():
        ui_print(f"  · {name} ({len(content)} симв.)", style="cyan")


def cmd_profiles() -> None:
    all_profiles = app_config.profiles()
    current = app_config.active_profile()
    requested = app_config.agent_profile()
    if not all_profiles:
        ui_info("Профили не заданы (секция profiles в agent.config.json).")
        return
    ui_print("[bold]Профили:[/bold]")
    for name in sorted(key for key in all_profiles if not key.startswith("_")):
        settings = all_profiles[name]
        mark = "→" if current and current["name"] == name else " "
        skills = ", ".join(_as_text_list(settings.get("skills"))) or "—"
        ui_print(f" {mark} [cyan]{name}[/cyan] — {settings.get('description') or ''}")
        ui_print(f"     навыки: {skills}", style="dim")
    if requested and not current:
        ui_error(f"Профиль «{requested}» не найден — работаю автоматически по стеку.")
    ui_info("Переключение: :profile <имя>, :profile auto, флаг --profile <имя>.")


def cmd_profile(arg: str = "") -> bool:
    name = (arg or "").strip()
    if name.lower() in ("list", "all"):
        cmd_profiles()
        return False
    if not name:
        current = app_config.active_profile()
        if current:
            ui_info(f"Активный профиль: {current['name']} — {current['description']}")
            ui_info(f"Навыки: {', '.join(current['skills']) or '—'}")
        else:
            ui_info("Профиль не задан — навыки выбираются по стеку проекта.")
        cmd_profiles()
        return False

    if name.lower() in ("auto", "none", "off", "-"):
        app_config.set_profile("")
        ui_info("Профиль сброшен: навыки снова выбираются по стеку проекта.")
        return True

    if not app_config.set_profile(name.lower()):
        ui_error(f"Неизвестный профиль: {name}")
        cmd_profiles()
        return False
    current = app_config.active_profile()
    ui_info(f"Профиль: {current['name']} — {current['description']}")
    return True


def cmd_model(arg: str = "") -> bool:
    """Показать/сменить модель GigaChat.

    Короткие имена: pro (GigaChat-3-Pro, по умолчанию), ultra, fast, max, lite.
    """
    name = (arg or "").strip()
    if not name or name.lower() in ("status", "info"):
        ui_info(f"модель: {app_config.MODEL}  ·  base_url: {app_config.BASE_URL}")
        ui_info(f"temperature: {app_config.temperature()}  ·  "
                f"max_tokens: {config_max_output_tokens() or 'по умолчанию API'}")
        ui_info(f"контекст: {fmt_num(app_config.CONTEXT_LIMIT)} токенов")
        ui_info(f"Доступные в конфиге: {', '.join(app_config.api_models())}")
        aliases = ", ".join(f"{short}→{long}"
                            for short, long in app_config.model_aliases().items())
        ui_info(f"Короткие имена: {aliases}")
        ui_info("Сменить: :model <имя>. Список доступных по ключу: :model list")
        return False

    if name.lower() == "list":
        ui_info(f"Из конфига: {', '.join(app_config.api_models())}")
        try:
            models = _get_client().models()
            ui_info(f"Доступны ключу: {', '.join(models)}")
        except GigaChatError as exc:
            ui_error(f"не удалось получить список моделей: {exc}")
        return False

    resolved = app_config.resolve_model(name)
    app_config.set_model(resolved)
    if _client_instance() is not None:
        _client_instance().model = app_config.MODEL
    ui_info(f"Модель: {app_config.MODEL}  ·  "
            f"контекст: {fmt_num(app_config.CONTEXT_LIMIT)} токенов")
    return True


def cmd_stream(arg: str = "") -> bool:
    value = (arg or "").strip().lower()
    if value in ("on", "true", "1", "вкл"):
        config_set_stream(True)
    elif value in ("off", "false", "0", "выкл"):
        config_set_stream(False)
    elif value:
        ui_error("Использование: :stream on | :stream off")
        return False
    ui_info(f"стриминг: {config_stream_summary()}")
    return False


def _refresh_system_prompt(messages: list) -> None:
    """Пересобирает системный промпт (он всегда первый в истории)."""
    prompt = build_system_prompt()
    if messages and messages[0].get("role") == "system":
        messages[0]["content"] = prompt
    else:
        messages.insert(0, {"role": "system", "content": prompt})


def cmd_mcp() -> None:
    if not mcp_manager or not mcp_manager.server_names():
        ui_info("MCP-серверы не подключены (нет mcp_config.json или ошибки).")
        return
    ui_print(f"[bold]MCP-серверы ({len(mcp_manager.server_names())}):[/bold]")
    for name in mcp_manager.server_names():
        ui_print(f"  · {name}", style="cyan")
    tools = mcp_manager.get_tools()
    ui_print(f"Инструментов: {len(tools)}")


def cmd_snapshots() -> None:
    items = list_snapshots()
    if not items:
        ui_info(f"Снапшотов нет ({backup_dir(PROJECT_ROOT)}).")
        return
    ui_print(f"[bold]Снапшоты[/bold] ({len(items)}): {backup_dir(PROJECT_ROOT)}")
    for item in items[:20]:
        files = ", ".join(item["files"][:3])
        more = f" (+{len(item['files']) - 3})" if len(item["files"]) > 3 else ""
        ui_print(f"  · {item['stamp']}  {human_size(item['size'])}  {files}{more}",
                 style="cyan")


def cmd_restore() -> None:
    items = list_snapshots()
    if not items:
        ui_error("Снапшотов нет.")
        return
    latest = items[0]
    ui_print(f"[bold]Последний снапшот:[/bold] {latest['stamp']}")
    for name in latest["files"][:20]:
        ui_print(f"  · {name}", style="cyan")
    if _ask("Восстановить эти файлы? (y/n): ") != "y":
        ui_info("Отменено.")
        return
    ui_print(restore_snapshot(stamp=latest["stamp"]), style="green")


def cmd_auto() -> None:
    global CONFIRM_MODE
    CONFIRM_MODE = not CONFIRM_MODE
    ui_info(f"Подтверждения: {'ВКЛ' if CONFIRM_MODE else 'ВЫКЛ'}")


def cmd_plan(arg: str = "") -> bool:
    global PLAN_MODE, CONFIRM_MODE, CONFIRM_BEFORE_PLAN
    value = (arg or "").strip().lower()

    if not value or value in ("status", "info"):
        done, total = plan_progress()
        progress = f", шагов {done} из {total}" if total else ""
        ui_info(f"планирование: {PLAN_MODE}{progress}  ·  подтверждения: "
                f"{'вкл' if CONFIRM_MODE else 'выкл'}")
        ui_info("Переключение: :plan on | approve | off | auto")
        return False

    if value in ("on", "plan", "planning"):
        PLAN_MODE = "planning"
        ui_info(f"Планирование ВКЛ: правки заблокированы, писать можно только "
                f"{PLAN_FILE}. Утвердить — :plan approve.")
        return True

    if value in ("approve", "ok", "go", "yes", "да", "run"):
        CONFIRM_BEFORE_PLAN = CONFIRM_MODE
        PLAN_MODE = "run"
        CONFIRM_MODE = False
        ui_info("План утверждён: автопилот, подтверждения выключены.")
        return True

    if value in ("off", "stop", "done", "exit", "auto", "default"):
        was_run = PLAN_MODE == "run"
        PLAN_MODE = "auto" if value in ("auto", "default") else "off"
        if was_run:
            CONFIRM_MODE = CONFIRM_BEFORE_PLAN
        ui_info(f"Планирование: {PLAN_MODE}, подтверждения: "
                f"{'вкл' if CONFIRM_MODE else 'выкл'}")
        return True

    ui_error("Использование: :plan [on|approve|off|auto]")
    return False


def cmd_doctor() -> None:
    """Диагностика: зависимости, сертификаты, ключ, API, конфиги, навыки."""
    import importlib.util

    ui_print("[bold]Окружение[/bold]")
    ui_print(f"  Python: {sys.version.split()[0]}  ({sys.executable})")
    ui_print(f"  ОС: {platform.system()} {platform.release()}")

    ui_print("[bold]Зависимости[/bold]")
    for module, hint in (
        ("httpx", "обязателен: pip install -r requirements.txt"),
        ("rich", "цветной вывод и спиннер"),
        ("prompt_toolkit", "удобный ввод и история команд"),
        ("mcp", "MCP-серверы инструментов"),
        ("pytest", "тесты"),
    ):
        found = importlib.util.find_spec(module) is not None
        mark = "[green]✓[/green]" if found else "[yellow]~[/yellow]"
        ui_print(f"  {mark} {module}" + ("" if found else f" — {hint}"))

    ui_print("[bold]GigaChat API[/bold]")
    ui_print(f"  base_url: {app_config.BASE_URL}")
    ui_print(f"  модель:   {app_config.MODEL}")
    ui_print(f"  scope:    {app_config.scope()}")

    credentials = app_config.credentials()
    if credentials:
        source = ("переменная окружения" if os.environ.get("GIGACHAT_CREDENTIALS")
                  or os.environ.get("GIGACHAT_API_KEY")
                  else "agent.config.json")
        masked = (credentials[:6] + "..." + credentials[-4:]
                  if len(credentials) > 12 else "***")
        ui_print(f"  [green]✓[/green] ключ авторизации задан ({source}, {masked})")
    else:
        ui_print("  [red]✗ ключ авторизации не найден[/red] — задайте "
                 "GIGACHAT_CREDENTIALS или api.credentials")

    verify = resolve_verify(app_config.ca_bundle_file(),
                            insecure=app_config.insecure_tls())
    ui_print(f"  сертификаты: {describe_ca(verify)}")
    if verify is False:
        ui_print("  [red]проверка TLS отключена — небезопасно[/red]")
    elif not (Path(__file__).parent / "certs" / "russian_trusted_ca_bundle.pem").is_file():
        ui_print("  [yellow]~ нет certs/russian_trusted_ca_bundle.pem[/yellow] — "
                 "TLS может не пройти (GigaChat использует сертификаты Минцифры)")

    if credentials:
        ui_print("  проверка соединения...")
        try:
            token = client_tokens_preview(verify)
            ui_print(f"  [green]✓[/green] токен получен ({token} символов)")
            try:
                models = _get_client().models()
                ui_print(f"  [green]✓[/green] модели доступны: {', '.join(models) or '—'}")
                if models and app_config.MODEL not in models:
                    ui_print(f"  [yellow]~[/yellow] модели {app_config.MODEL} нет в списке "
                             "— проверьте api.model")
            except GigaChatError as exc:
                ui_print(f"  [yellow]~[/yellow] список моделей: {exc}")
        except Exception as exc:
            ui_print(f"  [red]✗[/red] {type(exc).__name__}: {exc}")

    ui_print("[bold]Проект[/bold]")
    ui_print(f"  корень: {PROJECT_ROOT}")
    ui_print(f"  стек:   {stack_summary(PROJECT_ROOT)}")
    ui_print(f"  папка агента: {agent_home}")

    ui_print("[bold]Конфиги[/bold]")
    ui_print(f"  основной: {CONFIG_PATH}")
    for loaded in app_config.LOADED_CONFIGS:
        ui_print(f"  загружен: {loaded}")
    mcp_paths = mcp_config_paths(PROJECT_ROOT)
    if mcp_paths:
        for path in mcp_paths:
            ui_print(f"  MCP: {path}")
    else:
        ui_info("  MCP-конфигов нет (mcp_config.json)")

    tags = _skill_tags()
    available = skills_overview(skills_candidates(PROJECT_ROOT))
    loaded = project_skills_map()
    ui_print(f"[bold]Навыки[/bold] (теги: {', '.join(sorted(tags)) or '—'})")
    if available:
        for name in sorted(available):
            mark = "[green]✓[/green]" if name in loaded else "[dim]·[/dim]"
            ui_print(f"  {mark} {name}")
    else:
        ui_info(f"  папка skills/ пуста ({skills_candidates(PROJECT_ROOT)[0]})")

    if PLUGINS and (PLUGINS.loaded or PLUGINS.errors):
        ui_print(f"[bold]Плагины[/bold]: {PLUGINS.summary()}")

    ui_print("[bold]Линт[/bold]")
    rules = linter.describe_rules()
    if linter.lint_enabled():
        for rule in rules:
            ui_print(f"  · {rule.strip()}", style="dim")
    else:
        ui_info("  выключен или правила не заданы")


def client_tokens_preview(verify) -> int:
    """Получает токен (без клиента агента) — для проверки соединения."""
    from gigachat_client import TokenManager
    manager = TokenManager(
        app_config.credentials(),
        scope=app_config.scope(),
        auth_url=app_config.section("api").get("auth_url")
        or "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
        verify=verify,
        timeout=app_config.auth_timeout(),
    )
    return len(manager.get())


def cmd_config() -> None:
    exists = CONFIG_PATH.is_file()
    ui_print(f"[bold]Файл настроек:[/bold] {CONFIG_PATH}"
             + ("" if exists else "  (не найден — используются значения по умолчанию)"))
    for line in settings_summary().splitlines():
        ui_print(f"  {line}")
    ui_info("Правьте agent.config.json и перезапускайте агента.")


async def handle_command(cmd: str, messages: list) -> bool:
    command = cmd.strip().lower()
    argument = cmd.strip().split(None, 1)[1] if len(cmd.strip().split(None, 1)) > 1 else ""

    if command == ":help":
        cmd_help()
    elif command == ":clear":
        global CONTEXT_SIZE
        messages[:] = [messages[0]] if messages else []
        CONTEXT_SIZE = 0
        ui_info("История очищена (системный промпт сохранён).")
    elif command == ":tokens":
        cmd_tokens()
    elif command == ":context":
        cmd_context()
    elif command == ":tools":
        cmd_tools()
    elif command == ":lint":
        cmd_lint(argument)
    elif command == ":skills":
        cmd_skills()
    elif command == ":profile":
        if cmd_profile(argument):
            _refresh_system_prompt(messages)
    elif command == ":profiles":
        cmd_profiles()
    elif command == ":model":
        cmd_model(argument)
    elif command == ":stream":
        cmd_stream(argument)
    elif command == ":mcp":
        cmd_mcp()
    elif command == ":snapshots":
        cmd_snapshots()
    elif command == ":restore":
        cmd_restore()
    elif command == ":auto":
        cmd_auto()
    elif command == ":plan":
        if cmd_plan(argument):
            _refresh_system_prompt(messages)
    elif command == ":project":
        ui_info(f"Проект: {PROJECT_ROOT}")
    elif command == ":cache":
        if argument.strip() in ("clear", "clean", "y", "yes"):
            cmd_cache(force=True)
        else:
            cmd_cache()
    elif command == ":log":
        cmd_log()
    elif command == ":doctor":
        cmd_doctor()
    elif command == ":config":
        cmd_config()
    else:
        return False
    return True


# ---------- Интерактивный режим ----------

async def repl(system_prompt: str) -> None:
    messages = [{"role": "system", "content": system_prompt}]

    session = None
    if HAS_PT:
        try:
            history_file = cache_dir(PROJECT_ROOT) / "history.txt"
            history_file.parent.mkdir(parents=True, exist_ok=True)
            session = PromptSession(history=FileHistory(str(history_file)))
        except Exception as exc:
            ui_info(f"prompt_toolkit недоступен ({type(exc).__name__}), "
                    "использую обычный ввод")
            session = None

    ui_print(f"[bold cyan]{AGENT_NAME}[/bold cyan] — интерактивный режим")
    ui_info("Введите задачу или :help. Выход — :exit или Ctrl+D.")
    if LOG_PATH:
        ui_info(f"лог сессии: {LOG_PATH}")
    print()

    if ASK_CACHE_ON_START:
        maybe_ask_cache_clear()
        print()

    while True:
        try:
            if session:
                with patch_stdout():
                    user_input = await session.prompt_async(
                        ANSI("\x1b[1;36m>>> \x1b[0m"))
            else:
                user_input = input(">>> ")
        except (EOFError, KeyboardInterrupt):
            print()
            ui_info("Выход.")
            return

        user_input = user_input.strip()
        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit", ":q", ":exit"}:
            ui_info("Выход.")
            return

        if user_input.startswith(":"):
            if await handle_command(user_input, messages):
                continue
            ui_error(f"Неизвестная команда: {user_input}. Введите :help.")
            continue

        messages.append({"role": "user", "content": user_input})
        log_line("user", user_input[:500].replace("\n", " "))
        try:
            await _run_loop(messages)
        except KeyboardInterrupt:
            print()
            ui_info("Прервано. Продолжаем сессию.")


# ---------- Точка входа ----------

def _client_instance() -> GigaChatClient | None:
    """Уже созданный клиент (без создания нового) — для :model и :doctor."""
    return client


def _get_client() -> GigaChatClient:
    """Ленивое создание клиента GigaChat."""
    global client
    if client is None:
        if not app_config.credentials():
            ui_error("Ключ авторизации GigaChat не найден.")
            _print_key_hint()
            sys.exit(1)
        verify = resolve_verify(app_config.ca_bundle_file(),
                                insecure=app_config.insecure_tls())
        from gigachat_client import TokenManager
        tokens = TokenManager(
            app_config.credentials(),
            scope=app_config.scope(),
            auth_url=app_config.section("api").get("auth_url")
            or "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
            verify=verify,
            timeout=app_config.auth_timeout(),
        )
        client = GigaChatClient(
            tokens,
            base_url=app_config.BASE_URL,
            verify=verify,
            timeout=app_config.request_timeout(),
            model=app_config.MODEL,
        )
    return client


def _print_key_hint() -> None:
    if os.name == "nt":
        print('  Windows (cmd):        setx GIGACHAT_CREDENTIALS "<ключ авторизации>"')
        print('  Windows (PowerShell): $env:GIGACHAT_CREDENTIALS = "<ключ авторизации>"')
        print("  После setx переменная видна новым терминалам; агент также "
              "читает её из реестра Windows.")
    else:
        print('  Linux/macOS: export GIGACHAT_CREDENTIALS="<ключ авторизации>"')
    print("  Либо укажите ключ в api.credentials файла agent.config.json.")


async def main_async(args) -> None:
    global PROJECT_ROOT, CONFIRM_MODE, mcp_manager, ASK_CACHE_ON_START, SESSION_ID

    if args.list_profiles:
        PROJECT_ROOT = config_setup(args.project_root)
        cmd_profiles()
        return

    PROJECT_ROOT = config_setup(args.project_root)

    # Настройка инструментов и путей
    import tools
    tools.configure(PROJECT_ROOT)
    snapshot_set_root(PROJECT_ROOT, backup_dir(PROJECT_ROOT))
    digest_tools.configure(config_output_settings())
    digest_tools.set_output_dir(cache_dir(PROJECT_ROOT) / "output")
    linter.configure(config_lint_settings())

    if args.profile:
        app_config.set_profile(args.profile)

    # Диагностика работает без ключа: удобно проверить установку сразу.
    if args.doctor:
        _open_session_log()
        _load_plugins()
        if args.clear_cache:
            ui_print(clear_cache(cache_dir(PROJECT_ROOT)), style="green")
        cmd_doctor()
        return

    if not PROJECT_ROOT.is_dir():
        ui_error(f"Папка не найдена: {PROJECT_ROOT}")
        sys.exit(1)

    if args.profile and not app_config.active_profile():
        ui_error(f"Неизвестный профиль: {args.profile} (доступны: "
                 f"{', '.join(app_config.profile_names()) or 'нет'})")
        sys.exit(1)

    if args.no_confirm or args.yes:
        CONFIRM_MODE = False
    if args.no_cache_ask:
        ASK_CACHE_ON_START = False
    if args.model:
        # set_model сам разворачивает короткое имя и пересчитывает лимит контекста.
        app_config.set_model(args.model)
        if client is not None:
            client.model = app_config.MODEL

    _open_session_log()
    _load_plugins()

    if args.clear_cache:
        ui_print(clear_cache(cache_dir(PROJECT_ROOT)), style="green")

    SESSION_ID = f"gigachat-agent-{uuid_stamp()}"

    # Ключ проверяем после config_setup(): проектный конфиг тоже может его задать.
    if not app_config.credentials():
        ui_error("Ключ авторизации GigaChat не найден (ни GIGACHAT_CREDENTIALS, "
                 "ни api.credentials в конфиге).")
        _print_key_hint()
        sys.exit(1)

    ui_print(f"[bold]{AGENT_NAME}[/bold]  ·  проект: [cyan]{PROJECT_ROOT}[/cyan]")
    ui_print(f"                ·  модель: [cyan]{app_config.MODEL}[/cyan]  "
             f"·  подтверждения: {'выкл' if not CONFIRM_MODE else 'вкл'}")
    ui_info(f"API: {app_config.BASE_URL}  ·  scope: {app_config.scope()}")
    if PLAN_MODE != "auto":
        ui_info(f"планирование: {PLAN_MODE} ({PLAN_FILE})")
    ui_info(f"агент: {agent_home}")
    ui_info(f"стек проекта: {stack_summary(PROJECT_ROOT)}  ·  "
            f"автолинт: {'вкл' if linter.lint_enabled() else 'выкл'}")
    profile = app_config.active_profile()
    if profile:
        ui_info(f"профиль: {profile['name']} — {profile['description']}")
    else:
        ui_info("профиль: авто (навыки по стеку проекта) "
                "· сменить: --profile <имя> или :profile <имя>")
    ui_info(f"стриминг: {config_stream_summary()}  ·  "
            f"max_tokens: {config_max_output_tokens() or 'по умолчанию API'}  ·  "
            f"контекст: {fmt_num(app_config.CONTEXT_LIMIT)} токенов  "
            "· сменить: :stream, :model")
    try:
        skill_names = list(project_skills_map())
    except Exception:
        skill_names = []
    ui_info(f"навыки ({len(skill_names)}): {', '.join(skill_names) if skill_names else '—'}")
    for loaded in app_config.LOADED_CONFIGS:
        ui_info(f"конфиг: {loaded}")
    if PLUGINS and (PLUGINS.loaded or PLUGINS.errors):
        ui_info(f"плагины: {PLUGINS.summary()}")
    ui_info(f"автоснапшоты: включены ({backup_dir(PROJECT_ROOT)})")

    # MCP-серверы
    mcp_paths = mcp_config_paths(PROJECT_ROOT)
    if mcp_paths:
        servers = {}
        for path in mcp_paths:
            try:
                for server in await load_mcp_servers(
                    str(path), variables=config_variables(PROJECT_ROOT)
                ):
                    servers.setdefault(server.name, server)
            except Exception as exc:
                ui_error(f"MCP: {path}: {type(exc).__name__}: {exc}")
        if servers:
            mcp_manager = MCPManager()
            await mcp_manager.connect(list(servers.values()),
                                      roots=mcp_roots(PROJECT_ROOT))
            for error in mcp_manager.errors():
                ui_error(f"MCP: {error}")
            ui_info(f"MCP: {len(mcp_manager.get_tools())} инструментов "
                    f"из {len(servers)} серверов")

    print()

    try:
        system_prompt = build_system_prompt()
        if args.task:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": args.task},
            ]
            log_line("user", args.task[:500].replace("\n", " "))
            await _run_loop(messages)
            if args.show_tokens:
                print()
                cmd_tokens()
        else:
            await repl(system_prompt)
    finally:
        if mcp_manager:
            await mcp_manager.close()


def uuid_stamp() -> str:
    from uuid import uuid4
    return str(uuid4())[:8]


def main():
    parser = argparse.ArgumentParser(
        description=f"{AGENT_NAME} — помощник по коду на GigaChat API.")
    parser.add_argument("-p", "--project-root", default=None,
                        help="Корень проекта. По умолчанию — папка запуска.")
    parser.add_argument("--profile", default=None, metavar="ИМЯ",
                        help="Профиль (роль): python, php, frontend или свой "
                             "из секции profiles.")
    parser.add_argument("--model", default=None, metavar="МОДЕЛЬ",
                        help="Модель GigaChat на эту сессию: pro (по умолчанию), "
                             "ultra, fast, max, lite или полное имя "
                             "GigaChat-3-Pro.")
    parser.add_argument("--list-profiles", action="store_true",
                        help="Показать профили и выйти (ключ не нужен).")
    parser.add_argument("-t", "--task", help="Разовая задача. Без неё — REPL.")
    parser.add_argument("--no-confirm", action="store_true",
                        help="Отключить подтверждения.")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="Алиас --no-confirm (CI/автоматизация).")
    parser.add_argument("--show-tokens", action="store_true",
                        help="Статистика токенов после разовой задачи.")
    parser.add_argument("--doctor", action="store_true",
                        help="Диагностика (зависимости, сертификаты, ключ, API) и выход.")
    parser.add_argument("--clear-cache", action="store_true",
                        help="Очистить кэш проекта перед запуском.")
    parser.add_argument("--no-cache-ask", action="store_true",
                        help="Не спрашивать про очистку кэша.")
    parser.add_argument("--version", action="version",
                        version=f"{AGENT_NAME} {AGENT_VERSION}")
    args = parser.parse_args()

    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        print()
    except AuthError as exc:
        ui_error(str(exc))
        sys.exit(1)


if __name__ == "__main__":
    main()
