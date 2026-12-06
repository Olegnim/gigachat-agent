"""Тесты клиента GigaChat: OAuth-токен, разбор ошибок, формат истории."""

import json
import time

import pytest

from gigachat_client import (
    AuthError,
    ChatResult,
    GigaChatClient,
    TokenManager,
    _error_text,
    _humanize,
    _Token,
    sanitize_messages,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


# --- Токен ---

def test_token_expiry_normalized_from_milliseconds():
    manager = TokenManager("key")
    expires = manager._normalize_expiry(1_700_000_000_000)  # миллисекунды
    assert abs(expires - 1_700_000_000) < 1


def test_token_expiry_seconds_preserved():
    manager = TokenManager("key")
    assert manager._normalize_expiry(1_800_000_000) == 1_800_000_000


def test_token_expiry_missing_falls_back_to_default_ttl():
    manager = TokenManager("key")
    assert manager._normalize_expiry(None) > time.time() + 1700


def test_token_is_fresh_respects_margin():
    fresh = _Token(value="t", expires_at=time.time() + 300, refreshed_at=time.time())
    stale = _Token(value="t", expires_at=time.time() + 30, refreshed_at=time.time())
    assert fresh.is_fresh(margin=120)
    assert not stale.is_fresh(margin=120)


def test_get_token_requires_credentials():
    with pytest.raises(AuthError, match="не задан"):
        TokenManager("").get()


def test_get_token_reuses_cached_value(monkeypatch):
    manager = TokenManager("key")
    calls = []

    def fake_request():
        calls.append(1)
        return _Token(value=f"tok{len(calls)}", expires_at=time.time() + 1800,
                      refreshed_at=time.time())

    monkeypatch.setattr(manager, "_request_token", fake_request)
    assert manager.get() == "tok1"
    assert manager.get() == "tok1"
    assert len(calls) == 1
    # invalidate() заставляет взять новый токен
    manager.invalidate()
    assert manager.get() == "tok2"


# --- Ошибки ---

def test_error_text_prefers_user_message():
    response = FakeResponse(422, {
        "status": 422,
        "message": "Invalid params: bad",
        "error_details": {"http_status": 422, "user_message": "Invalid params: bad"},
    })
    assert _error_text(response) == "Invalid params: bad"


def test_error_text_without_json_returns_raw_text():
    response = FakeResponse(500, None, text="boom")
    assert _error_text(response) == "boom"


def test_humanize_image_unsupported_adds_hint():
    text = _humanize("Model does not support image")
    assert "GigaChat-2-Max" in text


def test_humanize_json_syntax_mentions_arguments():
    assert "arguments" in _humanize("Your request contains invalid JSON syntax.")


def test_gigachat_error_carries_status():
    from gigachat_client import GigaChatError

    error = GigaChatError("x", status_code=429)
    assert error.status_code == 429


# --- История сообщений ---

def test_sanitize_merges_system_messages_first():
    messages = [
        {"role": "user", "content": "привет"},
        {"role": "system", "content": "правило 1"},
        {"role": "system", "content": "правило 2"},
    ]
    result = sanitize_messages(messages)
    assert result[0]["role"] == "system"
    assert "правило 1" in result[0]["content"]
    assert "правило 2" in result[0]["content"]
    assert [m["role"] for m in result].count("system") == 1


def test_sanitize_converts_function_call_arguments_to_object():
    """GigaChat ждёт объект: со строкой он отвечает 400 «invalid JSON syntax»."""
    messages = [
        {"role": "user", "content": "read"},
        {"role": "assistant", "content": "",
         "function_call": {"name": "read_file", "arguments": '{"path": "a.py"}'}},
        {"role": "function", "name": "read_file", "content": '{"result": "x"}'},
    ]
    result = sanitize_messages(messages)
    assert result[1]["function_call"]["arguments"] == {"path": "a.py"}


def test_sanitize_accepts_object_arguments_as_is():
    messages = [
        {"role": "assistant", "content": "",
         "function_call": {"name": "f", "arguments": {"a": 1}}},
    ]
    result = sanitize_messages(messages)
    assert result[0]["function_call"]["arguments"] == {"a": 1}


def test_sanitize_drops_function_call_without_name():
    messages = [
        {"role": "assistant", "content": "текст",
         "function_call": {"arguments": "{}"}},
    ]
    result = sanitize_messages(messages)
    assert "function_call" not in result[0]


def test_sanitize_keeps_functions_state_id():
    messages = [
        {"role": "assistant", "content": "",
         "function_call": {"name": "f", "arguments": {}},
         "functions_state_id": "abc"},
    ]
    result = sanitize_messages(messages)
    assert result[0]["functions_state_id"] == "abc"


def test_sanitize_keeps_attachments():
    messages = [{"role": "user", "content": "смотри",
                 "attachments": ["file-id"]}]
    result = sanitize_messages(messages)
    assert result[0]["attachments"] == ["file-id"]


def test_sanitize_keeps_whitespace_only_text():
    """Пустые сообщения выбрасываются, но значимый текст не теряется."""
    messages = [
        {"role": "user", "content": ""},
        {"role": "user", "content": "  "},
        {"role": "user", "content": "норм"},
    ]
    result = sanitize_messages(messages)
    assert result[-1]["content"] == "норм"
    assert all(message["content"] != "" for message in result)


def test_sanitize_flattens_content_blocks():
    messages = [{"role": "user",
                 "content": [{"type": "text", "text": "часть"}]}]
    result = sanitize_messages(messages)
    assert result[0]["content"] == "часть"


# --- Разбор ответа ---

def test_parse_reads_function_call_and_state():
    client = GigaChatClient(TokenManager("k"), model="GigaChat-2")
    data = {
        "choices": [{
            "message": {
                "content": "",
                "function_call": {"name": "read_file", "arguments": {"path": "a.py"}},
                "functions_state_id": "state-1",
            },
            "finish_reason": "function_call",
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        "model": "GigaChat-2:1.0",
    }
    result = client._parse(data)
    assert result.has_function_call
    assert json.loads(result.function_call["arguments"]) == {"path": "a.py"}
    assert result.functions_state_id == "state-1"
    assert result.usage["total_tokens"] == 12
    assert result.content == ""


def test_parse_plain_answer():
    client = GigaChatClient(TokenManager("k"))
    result = client._parse({"choices": [{"message": {"content": "привет"},
                                         "finish_reason": "stop"}]})
    assert result.content == "привет"
    assert not result.has_function_call


def test_chat_result_streamed_flag_default():
    assert not hasattr(ChatResult(), "streamed")
