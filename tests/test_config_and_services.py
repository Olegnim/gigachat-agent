"""Тесты конфигурации, стека, навыков, линтера, digest и loop-guard."""

import json

import pytest

import config
from tools import digest, linter, loop_guard
from tools.stack import detect_tags, stack_summary


# --- config ---

def test_setup_returns_project_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert config.setup(str(tmp_path)) == tmp_path.resolve()


def test_parse_limit_formats():
    assert config._parse_limit("128k") == 128000
    assert config._parse_limit("1M") == 1_000_000
    assert config._parse_limit(65536) == 65536
    assert config._parse_limit("") == 0
    assert config._parse_limit("мусор") == 0


def test_profile_switch():
    config.setup(".")
    assert config.set_profile("python")
    profile = config.active_profile()
    assert profile["name"] == "python"
    assert "code-quality" in profile["skills"]
    assert config.set_profile("") is True
    assert config.active_profile() is None


def test_unknown_profile_returns_false():
    config.setup(".")
    assert config.set_profile("несуществующий") is False


def test_credentials_from_env(monkeypatch):
    config.setup(".")
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "env-key")
    assert config.credentials() == "env-key"


def test_scope_default():
    config.setup(".")
    assert config.scope().startswith("GIGACHAT_API_")


def test_settings_summary_contains_model():
    config.setup(".")
    assert "модель" in config.settings_summary()


def test_default_model_is_gigachat_3_pro():
    config.setup(".")
    assert config.MODEL == "GigaChat-3-Pro"


def test_context_limit_follows_model():
    """У GigaChat-3-Pro контекст вдвое меньше — полоса :context должна знать."""
    assert config.context_limit_for("GigaChat-3-Pro") == 241_674
    assert config.context_limit_for("GigaChat-3-Ultra") == 481_229
    assert config.context_limit_for("GigaChat-2") == 486_671


def test_context_limit_strips_version_suffix():
    assert config.context_limit_for("GigaChat-3-Pro:32.4.30.3") == 241_674


def test_context_limit_unknown_model_falls_back():
    assert config.context_limit_for("Какая-то-Модель") == config.DEFAULT_CONTEXT_LIMIT


def test_model_aliases_resolve():
    assert config.resolve_model("pro") == "GigaChat-3-Pro"
    assert config.resolve_model("ultra") == "GigaChat-3-Ultra"
    assert config.resolve_model("fast") == "GigaChat-3-Lightning"
    # Полное имя проходит без изменений
    assert config.resolve_model("GigaChat-2-Max") == "GigaChat-2-Max"


def test_set_model_updates_context_limit(monkeypatch):
    config.setup(".")
    try:
        config.set_model("ultra")
        assert config.MODEL == "GigaChat-3-Ultra"
        assert config.CONTEXT_LIMIT == 481_229
        config.set_model("pro")
        assert config.MODEL == "GigaChat-3-Pro"
        assert config.CONTEXT_LIMIT == 241_674
    finally:
        config.set_model("pro")


# --- stack ---

def test_detect_tags_python(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    tags = detect_tags(tmp_path)
    assert "python" in tags


def test_detect_tags_php(tmp_path):
    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"laravel/framework": "^10.0"}}), encoding="utf-8")
    tags = detect_tags(tmp_path)
    assert "php" in tags and "laravel" in tags


def test_detect_tags_node(tmp_path):
    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"react": "^18"}}), encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    tags = detect_tags(tmp_path)
    assert "javascript" in tags and "react" in tags and "typescript" in tags


def test_detect_tags_empty(tmp_path):
    assert detect_tags(tmp_path) == set()


def test_stack_summary_unknown(tmp_path):
    assert stack_summary(tmp_path) == "не определён"


def test_stack_summary_python(tmp_path):
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    summary = stack_summary(tmp_path)
    assert "python" in summary


# --- skills ---

def test_load_skills_by_tags(tmp_path):
    from skills_loader import load_skills_for_stack

    skill_dir = tmp_path / "py"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\ntags: [python]\n---\nправила python\n", encoding="utf-8")
    other = tmp_path / "php"
    other.mkdir()
    (other / "SKILL.md").write_text(
        "---\ntags: [php]\n---\nправила php\n", encoding="utf-8")
    plain = tmp_path / "common"
    plain.mkdir()
    (plain / "SKILL.md").write_text("общие правила\n", encoding="utf-8")

    loaded = load_skills_for_stack(tmp_path, {"python"})
    assert "py" in loaded and "common" in loaded and "php" not in loaded


def test_load_skills_only_filter(tmp_path):
    from skills_loader import load_skills_for_stack

    for name in ("a", "b"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "SKILL.md").write_text(f"текст {name}\n", encoding="utf-8")
    loaded = load_skills_for_stack(tmp_path, set(), only=["a"])
    assert list(loaded) == ["a"]


# --- linter ---

def test_lint_result_flags_syntax_error(project):
    linter.configure({"enabled": True, "timeout": 20, "rules": [
        {"ext": [".py"], "command": "python -m py_compile {file}",
         "label": "py_compile"}]})
    assert linter.lint_enabled()
    assert linter.run_lint(project / "nope.py") == ""
    (project / "bad.py").write_text("def f(:\n", encoding="utf-8")
    error = linter.run_lint(project / "bad.py")
    assert "SyntaxError" in error or "invalid syntax" in error.lower()


def test_lint_result_ok_for_valid_file(project):
    linter.configure({"enabled": True, "timeout": 20, "rules": [
        {"ext": [".py"], "command": "python -m py_compile {file}",
         "label": "py_compile"}]})
    (project / "good.py").write_text("x = 1\n", encoding="utf-8")
    assert linter.run_lint(project / "good.py") == ""


def test_lint_without_file_placeholder_is_skipped(project):
    linter.configure({"enabled": True, "timeout": 5, "rules": [
        {"ext": [".py"], "command": "python -c \"print(1)\"", "label": "noop"}]})
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    assert linter.run_lint(project / "a.py") == ""


# --- digest ---

def test_digest_keeps_small_results(project):
    digest.configure({"enabled": True, "max_chars": 50})
    digest.set_output_dir(project / "out")
    assert digest.compress_result("grep", "short") == "short"


def test_digest_compresses_large_result_and_saves_file(project):
    digest.configure({"enabled": True, "max_chars": 200, "head_lines": 2,
                      "tail_lines": 2, "keep_files": 10})
    digest.set_output_dir(project / "out")
    text = "\n".join(f"line {i}" for i in range(200)) + "\nERROR: boom"
    result = digest.compress_result("run_shell", text)
    assert "выжимка" in result
    assert "ERROR: boom" in result
    assert result.count("\n") < 40
    assert list((project / "out").glob("*.txt"))


def test_digest_no_digest_tools(project):
    digest.configure({"enabled": True, "max_chars": 10, "no_digest": ["read_file"]})
    digest.set_output_dir(project / "out")
    big = "x" * 100
    assert digest.compress_result("read_file", big) == big


# --- loop guard ---

def test_loop_guard_stops_after_repeats():
    guard = loop_guard.LoopGuard(repeat_limit=2)
    states = [guard.observe("f", {"a": 1}, "same") for _ in range(4)]
    assert states[0] == loop_guard.OK
    assert loop_guard.WARN in states
    assert states[-1] == loop_guard.STOP


def test_loop_guard_resets_on_different_call():
    guard = loop_guard.LoopGuard(repeat_limit=1)
    guard.observe("f", {"a": 1}, "x")
    guard.observe("f", {"a": 1}, "x")
    assert guard.observe("g", {}, "y") == loop_guard.OK


def test_loop_guard_disabled():
    guard = loop_guard.default_guard({"enabled": False})
    for _ in range(10):
        assert guard.observe("f", {}, "same") == loop_guard.OK
