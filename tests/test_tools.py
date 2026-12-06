"""Тесты инструментов: файлы, правки, поиск, защита путей."""

import pytest

import tools


def test_safe_path_relative(project):
    assert tools.safe_path("a.txt") == project.resolve() / "a.txt"


def test_safe_path_rejects_escape(project):
    with pytest.raises(ValueError, match="вне проекта"):
        tools.safe_path("../outside.txt")


def test_safe_path_rejects_absolute_outside(project):
    with pytest.raises(ValueError):
        tools.safe_path("C:/Windows/System32/drivers/etc/hosts")


def test_write_and_read_file(project):
    assert tools.write_file("a.py", "x = 1\n") .startswith("OK")
    content = tools.read_file("a.py")
    assert "x = 1" in content
    assert "     1\t" in content  # с номерами строк


def test_read_file_missing(project):
    assert tools.read_file("nope.py").startswith("ERROR")


def test_read_range(project):
    tools.write_file("a.py", "one\ntwo\nthree\n")
    result = tools.read_range("a.py", 2, 3)
    assert "two" in result and "three" in result and "one" not in result


def test_edit_file_exact(project):
    tools.write_file("a.py", "def f():\n    return 1\n")
    assert tools.edit_file("a.py", "return 1", "return 2").startswith("OK")
    assert "return 2" in tools.read_file("a.py")


def test_edit_file_with_wrong_indent_is_tolerated(project):
    """Модели часто присылают фрагмент с другим отступом."""
    tools.write_file("a.py", "def f():\n    return 1\n")
    assert tools.edit_file("a.py", "        return 1", "        return 2").startswith("OK")
    text = (project / "a.py").read_text(encoding="utf-8")
    assert text == "def f():\n    return 2\n"


def test_edit_file_multiline_indent_preserved(project):
    tools.write_file("a.py", "class A:\n    def f(self):\n        return 1\n")
    tools.edit_file("a.py", "def f(self):\nreturn 1", "def f(self):\nreturn 2")
    assert (project / "a.py").read_text(encoding="utf-8") == (
        "class A:\n    def f(self):\n        return 2\n"
    )


def test_edit_file_ambiguous_requires_replace_all(project):
    tools.write_file("a.py", "x = 1\nx = 1\n")
    result = tools.edit_file("a.py", "x = 1", "x = 2")
    assert result.startswith("ERROR") and "2 раз" in result


def test_edit_file_replace_all(project):
    tools.write_file("a.py", "x = 1\nx = 1\n")
    assert tools.edit_file("a.py", "x = 1", "x = 2", replace_all=True).startswith("OK")
    assert "x = 1" not in (project / "a.py").read_text(encoding="utf-8")


def test_edit_file_missing_fragment(project):
    tools.write_file("a.py", "abc\n")
    assert tools.edit_file("a.py", "zzz", "y").startswith("ERROR")


def test_list_dir_skips_service_dirs(project):
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("x", encoding="utf-8")
    (project / "__pycache__").mkdir()
    result = tools.list_dir(".")
    assert "src/" in result
    assert "__pycache__" not in result


def test_find_files(project):
    (project / "a.py").write_text("", encoding="utf-8")
    (project / "b.txt").write_text("", encoding="utf-8")
    result = tools.find_files("*.py")
    assert "a.py" in result and "b.txt" not in result


def test_grep_finds_line(project):
    tools.write_file("a.py", "alpha\nneedle here\n")
    result = tools.grep("needle")
    assert "a.py:2" in result


def test_grep_invalid_regex(project):
    assert tools.grep("[unclosed").startswith("ERROR")


def test_search_code_with_context(project):
    tools.write_file("a.py", "one\ntwo\nneedle\nfour\n")
    result = tools.search_code("needle", context=1)
    assert "two" in result and "four" in result


def test_file_outline_and_read_symbol(project):
    tools.write_file("m.py", "class A:\n    def method(self):\n        return 1\n")
    outline = tools.file_outline("m.py")
    assert "class A" in outline and "def method" in outline
    body = tools.read_symbol("method", "m.py")
    assert "return 1" in body


def test_diff_files(project):
    tools.write_file("a.txt", "one\ntwo\n")
    tools.write_file("b.txt", "one\nthree\n")
    result = tools.diff_files("a.txt", "b.txt")
    assert "-two" in result and "+three" in result


def test_move_and_delete(project):
    tools.write_file("a.txt", "data")
    assert tools.move_file("a.txt", "b.txt").startswith("OK")
    assert not (project / "a.txt").exists()
    assert tools.delete_file("b.txt").startswith("OK")
    assert not (project / "b.txt").exists()


def test_tools_registry_has_expected_names():
    for name in ("read_file", "write_file", "edit_file", "grep", "run_shell"):
        assert name in tools.REGISTRY


def test_tools_schema_is_gigachat_style():
    """Функции для API: {name, description, parameters} без обёртки function."""
    for schema in tools.TOOLS:
        assert set(schema) >= {"name", "description", "parameters"}
        assert "function" not in schema
        assert schema["parameters"]["type"] == "object"


def test_run_shell_executes(project):
    result = tools.run_shell("echo hello")
    assert "hello" in result
