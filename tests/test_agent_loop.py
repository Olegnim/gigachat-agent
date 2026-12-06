"""Сквозной тест цикла агента с подменённым GigaChat API (без сети).

Проверяет именно то, что ломается при неверном формате:
  * функции уходят в поле `functions` (а не `tools`);
  * продолжение после функции отправляется в формате, понятном GigaChat
    (function_call.arguments — объект, content сообщения function — JSON).
"""

import asyncio
import json

import pytest

import agent
from gigachat_client import ChatResult


class FakeClient:
    """Заглушка GigaChatClient: отдаёт очередь заранее заданных ответов."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def chat(self, messages, **params):
        self.requests.append({"messages": json.loads(json.dumps(messages)),
                              **params})
        return self.responses.pop(0)

    def stream(self, messages, **params):
        raise AssertionError("стриминг в этом тесте не используется")


@pytest.fixture
def sandbox(project, monkeypatch):
    agent.PROJECT_ROOT = project.resolve()
    import tools
    tools.configure(project.resolve())
    monkeypatch.setattr(tools, "PROJECT_ROOT", project.resolve())
    monkeypatch.setattr(agent, "_IMAGES", {})
    monkeypatch.setattr(agent, "_pending_images", [])
    monkeypatch.setattr(agent, "CONFIRM_MODE", False)
    monkeypatch.setattr(agent, "PLAN_MODE", "off")
    (project / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    return project


def run_loop(monkeypatch, responses):
    fake = FakeClient(responses)
    monkeypatch.setattr(agent, "_get_client", lambda: fake)
    messages = [{"role": "system", "content": "system"},
                {"role": "user", "content": "исправь a.py"}]
    asyncio.run(agent._run_loop(messages))
    return fake, messages


def test_loop_executes_function_then_answers(sandbox, monkeypatch):
    responses = [
        ChatResult(content="", function_call={
            "name": "edit_file",
            "arguments": json.dumps({"path": "a.py", "old_text": "return 1",
                                     "new_text": "return 2"}),
        }, functions_state_id="state-1", finish_reason="function_call",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
        ChatResult(content="Готово.", finish_reason="stop",
                   usage={"prompt_tokens": 20, "completion_tokens": 3,
                          "total_tokens": 23}),
    ]
    fake, messages = run_loop(monkeypatch, responses)

    # Файл действительно изменён
    assert "return 2" in (sandbox / "a.py").read_text(encoding="utf-8")

    # Функции передаются в поле functions (формат GigaChat)
    first = fake.requests[0]
    assert "functions" in first and "tools" not in first
    assert first["function_call"] == "auto"
    assert any(tool["name"] == "edit_file" for tool in first["functions"])

    # История второго запроса: assistant + function
    second_messages = fake.requests[1]["messages"]
    roles = [message["role"] for message in second_messages]
    assert roles == ["system", "user", "assistant", "function"]

    assistant = second_messages[2]
    assert assistant["function_call"]["name"] == "edit_file"
    # Ключевое: аргументы — объект, а не строка (иначе 400 у GigaChat)
    assert isinstance(assistant["function_call"]["arguments"], dict)
    assert assistant["functions_state_id"] == "state-1"

    function_message = second_messages[3]
    assert function_message["name"] == "edit_file"
    # Ключевое: content функции — JSON-объект строкой
    assert json.loads(function_message["content"])["result"].startswith("OK")


def test_loop_finishes_without_function_call(sandbox, monkeypatch):
    responses = [ChatResult(content="Ответ без вызова функции.",
                            finish_reason="stop",
                            usage={"prompt_tokens": 5, "total_tokens": 8})]
    fake, messages = run_loop(monkeypatch, responses)
    assert len(fake.requests) == 1
    assert len(messages) == 2  # ничего не добавилось


def test_loop_reports_unknown_tool_and_continues(sandbox, monkeypatch):
    responses = [
        ChatResult(content="", function_call={"name": "нет_такого",
                                              "arguments": "{}"},
                   finish_reason="function_call"),
        ChatResult(content="Ок.", finish_reason="stop"),
    ]
    fake, messages = run_loop(monkeypatch, responses)
    function_message = fake.requests[1]["messages"][-1]
    assert "ERROR" in function_message["content"]
    assert function_message["name"] == "нет_такого"


def test_loop_respects_plan_guard(sandbox, monkeypatch):
    agent.PLAN_MODE = "planning"
    responses = [
        ChatResult(content="", function_call={
            "name": "write_file",
            "arguments": json.dumps({"path": "b.py", "content": "x"}),
        }, finish_reason="function_call"),
        ChatResult(content="Ок.", finish_reason="stop"),
    ]
    run_loop(monkeypatch, responses)
    assert not (sandbox / "b.py").exists()


def test_loop_stops_on_repeated_identical_call(sandbox, monkeypatch):
    repeated = ChatResult(content="", function_call={
        "name": "read_file", "arguments": json.dumps({"path": "a.py"}),
    }, finish_reason="function_call")
    fake, messages = run_loop(monkeypatch, [repeated for _ in range(10)])
    # loop-guard останавливает сессию, а не крутит бесконечно
    assert len(fake.requests) <= 6


def test_tool_result_is_wrapped_as_json_object(sandbox, monkeypatch):
    responses = [
        ChatResult(content="", function_call={
            "name": "read_file", "arguments": json.dumps({"path": "a.py"}),
        }, finish_reason="function_call"),
        ChatResult(content="Ок.", finish_reason="stop"),
    ]
    fake, _ = run_loop(monkeypatch, responses)
    content = fake.requests[1]["messages"][-1]["content"]
    parsed = json.loads(content)
    assert set(parsed) == {"result"}
