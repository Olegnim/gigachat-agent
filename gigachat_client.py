"""
Клиент GigaChat API для агента.

Зачем свой клиент, а не SDK `gigachat`:
  * агент построен на OpenAI-совместимом протоколе (messages/choices/usage),
    а GigaChat REST API (/v1/chat/completions) отдаёт именно такую структуру;
  * появляется контроль над OAuth-токеном: он живёт 30 минут и периодически
    обновляется (см. «Получение токена доступа» в документации), а SDK делает
    это так, что неудобно переживать за фоне длинной сессии;
  * ошибки API приходят в GigaChat-формате {"status": ..., "message": ...},
    поэтому их проще разбирать в одном месте.

Документация:
  * авторизация и токен: /ru/gigachat/quickstart/ind-using-api
  * POST /v1/chat/completions: /ru/gigachat/api/reference/rest/post-chat
  * сертификаты Минцифры: /ru/gigachat/certificates
"""

from __future__ import annotations

import json
import os
import ssl
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx

# --- Константы API (значения по умолчанию; меняются через config.py) ---

AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
DEFAULT_BASE_URL = "https://api.giga.chat/v1"
DEFAULT_SCOPE = "GIGACHAT_API_PERS"

# Токен живёт 30 минут. Обновляем заранее, чтобы длинный ответ модели не
# оборвался на середине из-за протухшего токена.
TOKEN_REFRESH_MARGIN = 120.0   # секунд до истечения, когда считаем токен старым
TOKEN_DEFAULT_TTL = 1800.0     # если API не прислал expires_at


class GigaChatError(Exception):
    """Ошибка API GigaChat (с HTTP-статусом, если он был)."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class AuthError(GigaChatError):
    """Не удалось получить токен доступа (ключ, scope, сеть, сертификат)."""


# --- Токен доступа ---

@dataclass
class _Token:
    value: str
    expires_at: float          # unix-время (секунды) окончания действия
    refreshed_at: float

    def is_fresh(self, margin: float = TOKEN_REFRESH_MARGIN) -> bool:
        return bool(self.value) and (time.time() < self.expires_at - margin)


class TokenManager:
    """Получает и переиспользует OAuth access token.

    POST {AUTH_URL} с Basic-авторизацией ключом авторизации:
        Authorization: Basic <authorization_key>
        RqUID:         <uuid4>
        scope:         GIGACHAT_API_PERS | GIGACHAT_API_B2B | GIGACHAT_API_CORP
    Ответ: {"access_token": "...", "expires_at": <ms unix>}

    expires_at приходит в МИЛЛИсекундах — это легко спутать с секундами,
    поэтому нормализуем: значение больше 1e11 считаем миллисекундами.
    """

    def __init__(
        self,
        credentials: str,
        scope: str = DEFAULT_SCOPE,
        *,
        auth_url: str = AUTH_URL,
        verify: ssl.SSLContext | bool | str = True,
        timeout: float = 30.0,
    ):
        self.credentials = (credentials or "").strip()
        self.scope = scope or DEFAULT_SCOPE
        self.auth_url = auth_url
        self.verify = verify
        self.timeout = timeout
        self._token: _Token | None = None
        self._lock = threading.Lock()

    def _normalize_expiry(self, raw) -> float:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return time.time() + TOKEN_DEFAULT_TTL
        if value <= 0:
            return time.time() + TOKEN_DEFAULT_TTL
        # > 1e11 — это миллисекунды (год ~5138 в секундах), переводим в секунды.
        if value > 1e11:
            value /= 1000.0
        return value

    def _request_token(self) -> _Token:
        if not self.credentials:
            raise AuthError(
                "Ключ авторизации GigaChat не задан. Укажите GIGACHAT_CREDENTIALS "
                "(или GIGACHAT_API_KEY) либо api.credentials в agent.config.json."
            )
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "RqUID": str(uuid.uuid4()),
            "Authorization": f"Basic {self.credentials}",
        }
        try:
            with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
                response = http.post(
                    self.auth_url,
                    headers=headers,
                    data={"scope": self.scope},
                )
        except httpx.HTTPError as exc:
            raise AuthError(_ssl_hint(exc, self.auth_url)) from exc

        if response.status_code != 200:
            raise AuthError(
                f"Ошибка авторизации GigaChat (HTTP {response.status_code}): "
                f"{_error_text(response)}. Проверьте ключ авторизации, scope "
                f"({self.scope}) и срок действия ключа.",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AuthError(f"OAuth вернул не JSON: {response.text[:200]}") from exc

        access_token = payload.get("access_token") or ""
        if not access_token:
            raise AuthError(f"OAuth не вернул access_token: {payload}")
        return _Token(
            value=access_token,
            expires_at=self._normalize_expiry(payload.get("expires_at")),
            refreshed_at=time.time(),
        )

    def get(self, force: bool = False) -> str:
        """Возвращает действующий токен, получая новый при необходимости."""
        with self._lock:
            if not force and self._token and self._token.is_fresh():
                return self._token.value
            self._token = self._request_token()
            return self._token.value

    def invalidate(self) -> None:
        with self._lock:
            self._token = None

    def expires_in(self) -> int:
        """Сколько секунд осталось до истечения токена (0 — токена нет)."""
        if not self._token:
            return 0
        return max(0, int(self._token.expires_at - time.time()))


def _error_text(response: httpx.Response) -> str:
    """Достаёт человекочитаемое сообщение из ответа GigaChat.

    Формат ошибок GigaChat: {"status": 422, "message": "...",
    "error_details": {"http_status": 422, "user_message": "..."}}.
    Оба поля message полезнее, чем status, поэтому начинаем с них.
    """
    try:
        data = response.json()
    except ValueError:
        return (response.text or "").strip()[:500] or "(пустой ответ)"
    if isinstance(data, dict):
        details = data.get("error_details") or {}
        if isinstance(details, dict):
            user_message = details.get("user_message")
            if user_message:
                return _humanize(str(user_message)[:500])
        for key in ("message", "error", "detail"):
            if data.get(key):
                return _humanize(str(data[key])[:500])
        return str(data)[:500]
    return str(data)[:500]


def _humanize(text: str) -> str:
    """Переводит частые ошибки GigaChat в подсказку, что делать."""
    lowered = text.lower()
    if "does not support image" in lowered:
        return (f"{text} — выбранная модель не умеет читать изображения. "
                "Возьмите модель с поддержкой картинок (например, "
                "GigaChat-2-Max): флаг --model или команда :model.")
    if "invalid json syntax" in lowered:
        return (f"{text} — проверьте поле function_call.arguments: GigaChat "
                "ожидает JSON-объект, а не строку.")
    return text


def _ssl_hint(exc: Exception, url: str) -> str:
    """Понятное сообщение для ошибок TLS (сертификаты Минцифры)."""
    text = str(exc)
    lowered = text.lower()
    if (
        isinstance(exc, ssl.SSLError)
        or "certificate" in lowered
        or "ssl" in lowered
    ):
        return (
            f"Ошибка TLS при обращении к {url}: {text}\n"
            "GigaChat использует сертификаты Минцифры (НУЦ). Укажите корневой "
            "сертификат: api.ca_bundle_file в agent.config.json или переменная "
            "GIGACHAT_CA_BUNDLE_FILE. См. :doctor и README."
        )
    return f"Сетевая ошибка при обращении к {url}: {type(exc).__name__}: {text}"


# --- Клиент chat completions ---

@dataclass
class ChatResult:
    """Нормализованный ответ модели (как у OpenAI) + исходный JSON."""

    content: str = ""
    function_call: dict | None = None
    functions_state_id: str | None = None
    finish_reason: str | None = None
    usage: dict = field(default_factory=dict)
    model: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def has_function_call(self) -> bool:
        return bool(self.function_call and self.function_call.get("name"))


class GigaChatClient:
    """Клиент POST /chat/completions (совместим с OpenAI по структуре).

    Отличия от OpenAI, которые здесь учитываются:
      * для функций используются `functions` + `function_call` (без "tool_calls");
      * ответ функции — объект в `function_call.arguments` (отдаём строкой JSON,
        чтобы код агента не зависел от того, объект это или строка);
      * системный промпт — только первым сообщением и только один (422 иначе);
      * стриминг — SSE с `data: [DONE]`.
    """

    def __init__(
        self,
        token_manager: TokenManager,
        *,
        base_url: str = DEFAULT_BASE_URL,
        verify: ssl.SSLContext | bool | str = True,
        timeout: float = 120.0,
        model: str = "GigaChat-2",
    ):
        self.tokens = token_manager
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.verify = verify
        self.timeout = timeout
        self.model = model

    # --- низкий уровень ---

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "gigachat-cli-agent/1.0",
        }
        headers["Authorization"] = f"Bearer {self.tokens.get()}"
        if extra:
            headers.update({k: v for k, v in extra.items() if v})
        return headers

    def _post_chat(self, payload: dict, extra_headers: dict | None) -> httpx.Response:
        """POST с одной повторной попыткой при 401 (протух токен)."""
        url = f"{self.base_url}/chat/completions"
        response: httpx.Response | None = None
        for attempt in (1, 2):
            try:
                with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
                    response = http.post(url, headers=self._headers(extra_headers),
                                         json=payload)
            except httpx.HTTPError as exc:
                raise GigaChatError(_ssl_hint(exc, url)) from exc
            if response.status_code == 401 and attempt == 1:
                # Токен мог истечь раньше заявленного — берём новый и повторяем.
                self.tokens.invalidate()
                continue
            return response
        return response  # pragma: no cover - недостижимо

    def _check(self, response: httpx.Response) -> dict:
        if response.status_code != 200:
            raise GigaChatError(
                f"HTTP {response.status_code}: {_error_text(response)}",
                status_code=response.status_code,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise GigaChatError(f"API вернул не JSON: {response.text[:300]}") from exc

    # --- публичный интерфейс ---

    def chat(
        self,
        messages: list[dict],
        *,
        functions: list[dict] | None = None,
        function_call: object | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        max_tokens: int | None = None,
        repetition_penalty: float | None = None,
        session_id: str | None = None,
        model: str | None = None,
    ) -> ChatResult:
        payload = self._payload(
            messages,
            functions=functions,
            function_call=function_call,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            repetition_penalty=repetition_penalty,
            model=model,
        )
        response = self._post_chat(payload, {"X-Session-ID": session_id})
        return self._parse(self._check(response))

    def stream(
        self,
        messages: list[dict],
        *,
        functions: list[dict] | None = None,
        function_call: object | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        max_tokens: int | None = None,
        repetition_penalty: float | None = None,
        session_id: str | None = None,
        model: str | None = None,
    ):
        """Генератор событий потоковой генерации (SSE).

        Отдаёт ("delta", текст) по мере печати и последним — ("done", ChatResult)
        с собранным полным ответом. Если модель вызывает функцию, текст дельт
        пустой, а function_call приходит в финальном событии.
        """
        payload = self._payload(
            messages,
            functions=functions,
            function_call=function_call,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            repetition_penalty=repetition_penalty,
            model=model,
        )
        payload["stream"] = True
        url = f"{self.base_url}/chat/completions"
        chunks: list[str] = []
        result = ChatResult(model=payload.get("model", ""))
        headers = self._headers({
            "X-Session-ID": session_id,
            "Accept": "text/event-stream",
        })
        try:
            with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
                with http.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code != 200:
                        response.read()
                        raise GigaChatError(
                            f"HTTP {response.status_code}: {_error_text(response)}",
                            status_code=response.status_code,
                        )
                    for line in response.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        delta_text = self._merge_event(event, result)
                        if delta_text:
                            chunks.append(delta_text)
                            yield ("delta", delta_text)
        except httpx.HTTPError as exc:
            raise GigaChatError(_ssl_hint(exc, url)) from exc
        finally:
            result.content = "".join(chunks)

        yield ("done", result)

    def _merge_event(self, event: dict, result: ChatResult) -> str:
        """Обновляет результат по SSE-событию и возвращает кусок текста."""
        if event.get("model"):
            result.model = event["model"]
        if event.get("usage"):
            result.usage = event["usage"]
        text = ""
        for choice in event.get("choices") or []:
            if choice.get("finish_reason"):
                result.finish_reason = choice["finish_reason"]
            delta = choice.get("delta") or {}
            # Служебные события работы встроенных функций (text2image и др.):
            # роль function_in_progress — это прогресс, а не текст ответа.
            if delta.get("role") == "function_in_progress":
                continue
            content = delta.get("content")
            if content:
                text += content
            if delta.get("functions_state_id"):
                result.functions_state_id = delta["functions_state_id"]
            function_call = delta.get("function_call")
            if function_call:
                result.function_call = function_call
        return text

    def _payload(self, messages, *, functions, function_call, temperature,
                 top_p, max_tokens, repetition_penalty, model) -> dict:
        payload: dict = {
            "model": model or self.model,
            "messages": sanitize_messages(messages),
        }
        if functions:
            payload["functions"] = functions
            payload["function_call"] = function_call or "auto"
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if top_p is not None:
            payload["top_p"] = float(top_p)
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        if repetition_penalty is not None:
            payload["repetition_penalty"] = float(repetition_penalty)
        return payload

    def _parse(self, data: dict) -> ChatResult:
        choices = data.get("choices") or [{}]
        choice = choices[0] if choices else {}
        message = choice.get("message") or {}
        function_call = message.get("function_call") or None
        if function_call:
            function_call = dict(function_call)
            arguments = function_call.get("arguments")
            if not isinstance(arguments, str):
                # GigaChat отдаёт объект; наружу — строка, как в OpenAI,
                # чтобы вызывающий код не зависел от формата.
                function_call["arguments"] = json.dumps(
                    arguments or {}, ensure_ascii=False
                )
        return ChatResult(
            content=message.get("content") or "",
            function_call=function_call,
            functions_state_id=message.get("functions_state_id"),
            finish_reason=choice.get("finish_reason"),
            usage=data.get("usage") or {},
            model=data.get("model") or self.model,
            raw=data,
        )

    # --- вспомогательное ---

    def models(self) -> list[str]:
        """Список доступных моделей (GET /models)."""
        url = f"{self.base_url}/models"
        try:
            with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
                response = http.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            raise GigaChatError(_ssl_hint(exc, url)) from exc
        data = self._check(response)
        return [item.get("id", "") for item in data.get("data", []) if item.get("id")]

    def count_tokens(self, texts: list[str], model: str | None = None) -> int | None:
        """POST /tokens/count — оценка контекста. None, если метод недоступен."""
        url = f"{self.base_url}/tokens/count"
        payload = {"model": model or self.model, "input": texts}
        try:
            with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
                response = http.post(url, headers=self._headers(), json=payload)
            if response.status_code != 200:
                return None
            data = response.json()
            tokens = data[0].get("tokens") if isinstance(data, list) and data else None
            return int(tokens) if tokens is not None else None
        except (httpx.HTTPError, ValueError, TypeError, IndexError):
            return None

    def download_file(self, file_id: str) -> bytes:
        """GET /files/{id}/content — например, картинка из text2image."""
        url = f"{self.base_url}/files/{file_id}/content"
        with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
            response = http.get(url, headers=self._headers())
        if response.status_code != 200:
            raise GigaChatError(
                f"Не удалось скачать файл {file_id}: HTTP {response.status_code}",
                status_code=response.status_code,
            )
        return response.content

    def upload_image(self, path: str | Path) -> str:
        """POST /files — загружает изображение в хранилище, возвращает file_id.

        Изображения GigaChat принимает не inline (base64), а идентификатором
        файла в массиве `attachments` сообщения пользователя.
        """
        file_path = Path(path)
        if not file_path.is_file():
            raise GigaChatError(f"Файл не найден: {file_path}")
        suffix = file_path.suffix.lower()
        content_type = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
            ".tiff": "image/tiff",
        }.get(suffix, "application/octet-stream")
        purpose = "general" if suffix != ".tif" else "general"

        url = f"{self.base_url}/files"
        headers = self._headers()
        headers.pop("Content-Type", None)   # его выставит multipart-кодировщик
        try:
            with file_path.open("rb") as handle:
                files = {"file": (file_path.name, handle.read(), content_type)}
            with httpx.Client(verify=self.verify, timeout=self.timeout) as http:
                response = http.post(url, headers=headers, files=files,
                                     data={"purpose": purpose})
        except httpx.HTTPError as exc:
            raise GigaChatError(_ssl_hint(exc, url)) from exc
        if response.status_code not in (200, 201):
            raise GigaChatError(
                f"Не удалось загрузить {file_path.name}: HTTP "
                f"{response.status_code}: {_error_text(response)}",
                status_code=response.status_code,
            )
        try:
            file_id = response.json().get("id")
        except ValueError as exc:
            raise GigaChatError("Загрузка файла вернула не JSON") from exc
        if not file_id:
            raise GigaChatError(f"Ответ загрузки без id: {response.text[:200]}")
        return str(file_id)


def sanitize_messages(messages: list[dict]) -> list[dict]:
    """Приводит историю к формату, который принимает GigaChat.

    Правила, из-за которых API отвечает 422:
      * системный промпт должен быть первым и в единственном экземпляре;
      * в роли `function` обязательны name/content (и id не мешает);
      * пустые сообщения и пустой content отбрасываются;
      * вместе с function_call в assistant обязателен functions_state_id,
        иначе «every assistant function call must have a result in history».

    Функция чистая (не меняет входной список), чтобы её было просто тестировать.
    """
    system_parts: list[str] = []
    body: list[dict] = []

    for message in messages:
        role = (message.get("role") or "").strip()
        content = message.get("content")
        if role == "system":
            text = _content_to_text(content)
            if text:
                system_parts.append(text)
            continue

        if role == "assistant":
            item: dict = {"role": "assistant", "content": _content_to_text(content)}
            function_call = message.get("function_call")
            if function_call:
                if not function_call.get("name"):
                    # Без имени API отвечает 422: такой вызов бесполезен.
                    function_call = None
            if function_call:
                arguments = function_call.get("arguments")
                if isinstance(arguments, str):
                    # GigaChat ждёт ОБЪЕКТ, а не строку с JSON: со строкой
                    # отвечает 400 «Your request contains invalid JSON syntax».
                    try:
                        arguments = json.loads(arguments or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                if not isinstance(arguments, dict):
                    arguments = {}
                item["function_call"] = {
                    "name": function_call.get("name", ""),
                    "arguments": arguments,
                }
                if function_call.get("id"):
                    item["function_call"]["id"] = function_call["id"]
                if message.get("functions_state_id"):
                    item["functions_state_id"] = message["functions_state_id"]
            if item["content"] or item.get("function_call"):
                body.append(item)
            continue

        if role == "function":
            item = {
                "role": "function",
                "name": message.get("name") or "",
                "content": _content_to_text(content),
            }
            body.append(item)
            continue

        # user (и всё остальное, что не system/assistant/function)
        item = {"role": role or "user", "content": _content_to_text(content)}
        if message.get("attachments"):
            item["attachments"] = list(message["attachments"])
        if item["content"] or item.get("attachments"):
            body.append(item)

    result: list[dict] = []
    if system_parts:
        result.append({"role": "system", "content": "\n\n".join(system_parts)})
    result.extend(body)
    return result


def _content_to_text(content) -> str:
    """content может быть строкой или списком блоков (vision) — нужен текст."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


def resolve_verify(ca_bundle_file: str | Path | None, insecure: bool = False):
    """ssl-контекст для httpx с сертификатами Минцифры.

    Порядок:
      1. insecure=True — проверка выключена (только для отладки, небезопасно);
      2. ca_bundle_file из конфига — берём его;
      3. переменная GIGACHAT_CA_BUNDLE_FILE / SSL_CERT_FILE — стандартный путь
         Python к дополнительным корневым сертификатам;
      4. certs/russian_trusted_ca_bundle.pem рядом с проектом;
      5. системное хранилище (Windows/macOS) через truststore, если он есть.
    """
    if insecure:
        return False

    candidates: list[Path] = []
    if ca_bundle_file:
        candidates.append(Path(ca_bundle_file).expanduser())
    for env_name in ("GIGACHAT_CA_BUNDLE_FILE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        value = os.environ.get(env_name)
        if value:
            candidates.append(Path(value).expanduser())
    candidates.append(Path(__file__).resolve().parent / "certs" / "russian_trusted_ca_bundle.pem")

    for path in candidates:
        if path and path.is_file():
            try:
                return ssl.create_default_context(cafile=str(path))
            except (ssl.SSLError, OSError):
                continue

    # Системное хранилище (на Windows корпоративные/НУЦ-корни могут быть там).
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return True


def describe_ca(verify) -> str:
    """Короткое описание, откуда взяты корневые сертификаты (для :doctor)."""
    if verify is False:
        return "проверка TLS отключена (небезопасно)"
    if isinstance(verify, ssl.SSLContext):
        stats = verify.cert_store_stats()
        return f"CA bundle, сертификатов в хранилище: {stats.get('x509_ca', '?')}"
    return "системное хранилище сертификатов"


def make_client(config_module, *, verbose: bool = True) -> GigaChatClient:
    """Создаёт клиента из настроек config.py (общая точка для agent/app)."""
    credentials = config_module.credentials()
    verify = resolve_verify(
        config_module.ca_bundle_file(),
        insecure=config_module.insecure_tls(),
    )
    tokens = TokenManager(
        credentials,
        scope=config_module.scope(),
        verify=verify,
        timeout=config_module.auth_timeout(),
    )
    return GigaChatClient(
        tokens,
        base_url=config_module.BASE_URL,
        verify=verify,
        timeout=config_module.request_timeout(),
        model=config_module.MODEL,
    )
