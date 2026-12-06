"""
Определение стека проекта: какие технологии, менеджеры пакетов, тесты.

Нужно для двух вещей:
  * показать стек в системном промпте (чтобы модель не гадала, как запускать);
  * выбрать навыки (skills) для профиля.

Ошибки чтения файлов не считаются фатальными: нечитаемый манифест просто
не даёт сигнала.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# Маркеры: файл/маска → теги стека.
_MARKERS: list[tuple[str, tuple[str, ...]]] = [
    ("composer.json", ("php", "composer")),
    ("artisan", ("php", "laravel")),
    ("package.json", ("javascript", "npm")),
    ("pnpm-lock.yaml", ("javascript", "pnpm")),
    ("yarn.lock", ("javascript", "yarn")),
    ("tsconfig.json", ("typescript",)),
    ("next.config.js", ("nextjs",)),
    ("vite.config.ts", ("vite",)),
    ("vite.config.js", ("vite",)),
    ("pyproject.toml", ("python",)),
    ("requirements.txt", ("python", "pip")),
    ("setup.py", ("python",)),
    ("Pipfile", ("python", "pipenv")),
    ("poetry.lock", ("python", "poetry")),
    ("manage.py", ("python", "django")),
    ("go.mod", ("go",)),
    ("Cargo.toml", ("rust",)),
    ("pom.xml", ("java", "maven")),
    ("build.gradle", ("java", "gradle")),
    ("build.gradle.kts", ("kotlin", "gradle")),
    ("Gemfile", ("ruby",)),
    ("*.csproj", ("csharp", "dotnet")),
    ("Package.swift", ("swift",)),
    ("CMakeLists.txt", ("cpp", "cmake")),
    ("Dockerfile", ("docker",)),
    ("docker-compose.yml", ("docker",)),
    ("docker-compose.yaml", ("docker",)),
    ("Chart.yaml", ("kubernetes", "helm")),
]

_DEP_TAGS = {
    "laravel/framework": "laravel",
    "symfony/framework-bundle": "symfony",
    "django": "django",
    "flask": "flask",
    "fastapi": "fastapi",
    "react": "react",
    "vue": "vue",
    "svelte": "svelte",
    "@angular/core": "angular",
    "express": "express",
    "next": "nextjs",
    "pytest": "pytest",
}

_TEXT_LIMIT = 400_000


def _read(path: Path) -> str:
    try:
        if path.stat().st_size > _TEXT_LIMIT:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _iter_markers(root: Path):
    """Проверяет маркеры на верхнем уровне и до 3 уровней вложенности."""
    for depth in range(4):
        pattern = "/".join(["*"] * depth) if depth else "*"
        for marker, tags in _MARKERS:
            for found in root.glob(f"{pattern}/{marker}" if depth else marker):
                if found.exists():
                    yield found, tags


def detect_tags(project_root: Path | str) -> set[str]:
    """Теги технологий проекта (множество строк)."""
    root = Path(project_root)
    if not root.is_dir():
        return set()

    tags: set[str] = set()
    for found, marker_tags in _iter_markers(root):
        tags.update(marker_tags)

        name = found.name
        if name == "package.json":
            data = _safe_json(found)
            deps = {}
            for key in ("dependencies", "devDependencies", "peerDependencies"):
                deps.update(data.get(key) or {})
            for dep, tag in _DEP_TAGS.items():
                if dep in deps:
                    tags.add(tag)
            if deps.get("typescript") or (root / "tsconfig.json").is_file():
                tags.add("typescript")
        elif name == "pyproject.toml":
            text = _read(found).lower()
            for dep, tag in _DEP_TAGS.items():
                if re.search(rf"\b{re.escape(dep)}\b", text):
                    tags.add(tag)
        elif name == "requirements.txt":
            text = _read(found).lower()
            for dep, tag in _DEP_TAGS.items():
                if re.search(rf"^{re.escape(dep)}\b", text, re.MULTILINE):
                    tags.add(tag)
            if re.search(r"^django\b", text, re.MULTILINE):
                tags.add("django")
        elif name == "composer.json":
            data = _safe_json(found)
            deps = {}
            deps.update(data.get("require") or {})
            deps.update(data.get("require-dev") or {})
            for dep, tag in _DEP_TAGS.items():
                if dep in deps:
                    tags.add(tag)

    # Признаки по структуре
    if (root / ".git").exists():
        tags.add("git")
    if any(root.glob("tests")) or any(root.glob("**/test_*.py")):
        tags.add("tests")
    if (root / "pytest.ini").is_file() or (root / "tox.ini").is_file():
        tags.add("pytest")
    return tags


def _safe_json(path: Path) -> dict:
    text = _read(path)
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


_RUN_HINTS = (
    ("laravel", "php artisan"),
    ("django", "python manage.py"),
    ("maven", "mvn"),
    ("gradle", "./gradlew"),
    ("npm", "npm <script>"),
    ("pnpm", "pnpm <script>"),
    ("yarn", "yarn <script>"),
    ("poetry", "poetry run"),
    ("pip", "pip / python -m"),
    ("cargo", "cargo"),
    ("go", "go test ./..."),
    ("composer", "composer"),
    ("dotnet", "dotnet"),
    ("cmake", "cmake"),
)


def stack_summary(project_root: Path | str) -> str:
    """Человекочитаемая сводка: «python, fastapi, pytest · pytest».

    Формат: основные теги через запятую, затем (если есть) команды запуска.
    """
    tags = detect_tags(project_root)
    if not tags:
        return "не определён"

    language_tags = {
        "php", "python", "javascript", "typescript", "go", "rust", "java",
        "kotlin", "csharp", "swift", "ruby", "cpp",
    }
    languages = sorted(tags & language_tags)
    frameworks = sorted(tags - language_tags - {"git", "tests", "docker", "helm", "kubernetes"})
    extras = sorted(tags & {"docker", "helm", "kubernetes", "git"})

    parts = []
    if languages:
        parts.append(", ".join(languages))
    elif frameworks:
        parts.append(frameworks.pop(0))
    if frameworks:
        parts.append("/".join(frameworks))
    if extras:
        parts.append("/".join(extras))

    hints = [f"{name} ({bash})" for name, bash in _RUN_HINTS if name in tags]
    summary = " · ".join(parts) if parts else "не определён"
    if hints:
        summary += " — запуск: " + ", ".join(hints)
    return summary


def test_command(project_root: Path | str) -> str:
    """Подсказка, чем запускать тесты в этом проекте."""
    tags = detect_tags(project_root)
    if "pytest" in tags or "python" in tags:
        return "python -m pytest -q"
    if "npm" in tags and "typescript" in tags:
        return "npm test"
    if "composer" in tags:
        return "composer test"
    if "go" in tags:
        return "go test ./..."
    if "cargo" in tags:
        return "cargo test"
    if "maven" in tags:
        return "mvn -q test"
    if "gradle" in tags:
        return "./gradlew test"
    return ""


def describe_project(project_root: Path | str) -> str:
    """Многострочное описание для системного промпта."""
    root = Path(project_root)
    tags = detect_tags(root)
    lines = [f"Стек: {stack_summary(root)}"]
    if tags:
        lines.append("Теги: " + ", ".join(sorted(tags)))
    command = test_command(root)
    if command:
        lines.append(f"Тесты: {command}")
    return "\n".join(lines)
