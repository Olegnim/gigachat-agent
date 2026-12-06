# GigaChat CLI Agent — план и заметки

## Что сделано

Проект переведён с DeepSeek/OpenAI-совместимого агента на **GigaChat API**.

| Было | Стало |
|---|---|
| `from openai import OpenAI`, `chat.completions.create(tools=...)` | свой клиент `gigachat_client.py`, `functions` + `function_call` |
| `base_url = https://gigachat.dev/...` (домена нет) | `https://api.giga.chat/v1` |
| ключ = токен доступа | ключ авторизации → OAuth-токен (живёт 30 мин, обновляется сам) |
| несуществующий `gigachat_sdk` | пакет не нужен: REST через `httpx` |
| `tools.stack` / `tools.cache` отсутствовали | модули реализованы |
| `config.py` — заглушки, конфиг не читался | полное чтение `agent.config.json` |
| `mcp_integration.py` — синтаксическая ошибка | рабочий MCP-клиент |
| `REGISTRY = {}` (нет инструментов) | 21 инструмент + плагины + MCP |
| `thinking` / `reasoning_effort` / `top_p` для DeepSeek | `repetition_penalty`, `max_tokens`, `temperature` — параметры GigaChat |
| изображения как base64 `image_url` | загрузка файла (`POST /files`) → `attachments` |

## Особенности GigaChat API (проверено на живом API)

Эти четыре правила важнее всего — на них легко наступить:

1. **`function_call.arguments` в истории — JSON-объект, не строка.**
   Если передать строку `'{"path": "a.py"}'`, API отвечает
   `400 Your request contains invalid JSON syntax`. Ответ модели, наоборот,
   приходит объектом.
2. **`content` сообщения с ролью `function` — JSON-объект в виде строки.**
   `def f(): pass` → `422 invalid function result ... JSON parse error`.
   Поэтому агент всегда шлёт `{"result": "..."}`.
3. **Системный промпт — только первым и только один.** Иначе
   `422 system message must be the first message`.
4. **Вызов функции обязан иметь результат в истории**, и нужно переносить
   `functions_state_id` в assistant-сообщение, иначе
   `422 every assistant function call must have a result in history`.

Дополнительно:

- сообщения роли `function_in_progress` в стриминге — это прогресс встроенных
  функций, а не текст ответа (их нужно пропускать);
- `expires_at` от OAuth приходит в **миллисекундах**;
- картинки читают не все модели: `GigaChat-2` отвечает
  `422 Model does not support image` — нужен `GigaChat-2-Max` и т.п.;
- TLS использует сертификаты **НУЦ Минцифры** — без них
  `CERTIFICATE_VERIFY_FAILED` (набор кладётся в `certs/`).

## Модель по умолчанию

`GigaChat-3-Pro` (был `GigaChat-2`). Замеры на задачах агента:

| Модель | простая правка | сложная (3 файла + тест) | скорость |
|---|---|---|---|
| GigaChat-3-Pro | ✓ | ✓ | 3.4 с |
| GigaChat-3-Ultra | ✓ | ✓ | 5.1 с |
| GigaChat-3-Lightning | ✓ | ✓ | 2.7 с |
| GigaChat-2 | ✓ | ✓ | 3.1 с |
| GigaChat-2-Max | ✓ | ✗ (1/2, 13 вызовов) | 23.1 с |

Лимиты контекста взяты из ответов API (`422 CONTEXT_TOO_LONG`):
`GigaChat-3-Pro` — 241 674 токена, остальные — ~481–486 тыс. Поэтому
`api.context_limit: "auto"` считает лимит по выбранной модели.

## Что можно улучшить дальше

- **Подсчёт токенов заранее**: `POST /tokens/count` — клиент умеет
  (`count_tokens`), но полоса контекста пока строится по `usage.prompt_tokens`.
- **`response_format: json_schema`** — структурный вывод для строгих ответов.
- **Параллельные функции** (`/v2/chat/completions`, `parallel_tool_calls`) —
  только для `GigaChat-3-Ultra`.
- **Мост к VS Code**: каталог `vscode-extension/` пуст, `tools/vscode.py`
  удалён; команда `:vscode` не реализована.
- **Документы вместо текста**: `attachments` для PDF/DOCX уже поддерживаются
  API — сейчас реализованы только изображения.
- **Кэш ответов** и повторное использование `X-Session-ID` между запусками
  (сейчас `precached_prompt_tokens` работает в рамках сессии).
