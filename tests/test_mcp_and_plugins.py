"""Тесты плагинов и MCP-нормализации (без запуска серверов)."""

import pytest

from plugins_loader import PluginLoadResult, load_plugins


def _write_plugin(directory, name, body):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.py"
    path.write_text(body, encoding="utf-8")
    return path


def test_load_plugins_registers_tool(tmp_path):
    _write_plugin(tmp_path, "demo",
                  "def register(api):\n"
                  "    def hello(name):\n"
                  "        '''Поздороваться.'''\n"
                  "        return 'hi ' + name\n"
                  "    api.tool('hello', hello, {'name': {'type': 'string'}},\n"
                  "             required=['name'])\n")
    result = load_plugins([tmp_path])
    assert isinstance(result, PluginLoadResult)
    assert result.loaded == ["demo"]
    assert result.errors == []
    assert result.handlers["hello"]("x") == "hi x"
    assert result.tools[0]["name"] == "hello"
    assert result.tools[0]["parameters"]["required"] == ["name"]


def test_plugin_without_register_is_reported(tmp_path):
    _write_plugin(tmp_path, "bad", "x = 1\n")
    result = load_plugins([tmp_path])
    assert any("register" in error for error in result.errors)


def test_plugin_import_error_is_reported(tmp_path):
    _write_plugin(tmp_path, "broken", "import definitely_missing_module\n")
    result = load_plugins([tmp_path])
    assert result.errors
    assert "broken" in result.errors[0]


def test_plugin_duplicate_name_rejected(tmp_path):
    _write_plugin(tmp_path, "dup",
                  "def register(api):\n"
                  "    api.tool('same', lambda: '1', {})\n"
                  "    api.tool('same', lambda: '2', {})\n")
    result = load_plugins([tmp_path])
    assert result.errors
    assert "уже существует" in result.errors[0]


def test_plugin_dangerous_flag(tmp_path):
    _write_plugin(tmp_path, "danger",
                  "def register(api):\n"
                  "    api.tool('rm', lambda: 'x', {}, dangerous=True)\n")
    result = load_plugins([tmp_path])
    assert "rm" in result.dangerous


def test_missing_directory_is_ignored(tmp_path):
    result = load_plugins([tmp_path / "nope"])
    assert result.loaded == [] and result.errors == []


@pytest.mark.parametrize("attr", ["inputSchema", "input_schema"])
def test_mcp_tool_schema_supports_both_field_names(attr):
    from mcp_integration import _to_openai_tool

    class Tool:
        name = "echo"
        description = "Эхо"

    setattr(Tool, attr, {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    })
    schema = _to_openai_tool(Tool(), "srv")
    assert schema["name"] == "srv__echo"
    assert schema["parameters"]["properties"]["text"]["type"] == "string"
    assert schema["parameters"]["required"] == ["text"]


def test_mcp_tool_without_schema_defaults_to_object():
    from mcp_integration import _to_openai_tool

    class Tool:
        name = "t"
        description = ""

    schema = _to_openai_tool(Tool(), "s")
    assert schema["parameters"] == {"type": "object", "properties": {},
                                    "required": []}
