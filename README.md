# GigaChat CLI Agent

CLI-агент для работы с кодом через **GigaChat API**: читает и правит файлы,
ищет по коду, запускает тесты и линтеры, работает с MCP-серверами.

Это порт агента, рассчитанного на OpenAI-совместимые API, на GigaChat:
у модели вызываются функции GigaChat (`functions` / `function_call`),
авторизация идёт через OAuth-токен, а TLS проверяется сертификатами Минцифры.

## Возможности

- автоопределение стека проекта (`composer.json`, `package.json`, `pyproject.toml`, …);
- профили (роли) агента: `--profile python|php|frontend|...`;
- навыки (`skills/*/SKILL.md`) под стек проекта или профиль;
- автолинт сразу после правки файла;
- защита от зацикливания и лимит шагов (`agent.max_steps`);
- подтверждение опасных операций, снапшоты и откат (`:restore`);
- мягкое планирование (`:plan`): агент пишет план в `PLAN.md` целевого проекта
  и отмечает выполненные шаги;
- MCP-серверы инструментов (`mcp_config.json`), плагины (`register(api)`);
- стриминг ответа (`:stream`), передача изображений (`read_image`).

## Установка

Нужен **Python 3.11 или новее** — нижняя граница объявлена в `pyproject.toml`
(`requires-python = ">=3.11"`).

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Обязательны только `httpx` и `certifi`, остальное — по желанию: без него агент
работает в упрощённом режиме. Состав и эффект каждого пакета — в разделе
«Зависимости».

### Ключ авторизации

Ключ берётся из личного кабинета Studio → **Настройки API** → **Получить ключ**
(это *Authorization Key*, а не токен доступа).

```powershell
# PowerShell — только для текущего окна
$env:GIGACHAT_CREDENTIALS = "<ключ авторизации>"

# постоянно (новые терминалы)
setx GIGACHAT_CREDENTIALS "<ключ авторизации>"
```

Либо укажите его в `api.credentials` файла `agent.config.json`.

Tariff выставляется в `api.scope`: `GIGACHAT_API_PERS` (физлицо),
`GIGACHAT_API_B2B` (ИП/юрлицо) или `GIGACHAT_API_CORP`.

### Сертификаты Минцифры

GigaChat использует сертификаты **НУЦ Минцифры**. Без них TLS-проверка падает
с `CERTIFICATE_VERIFY_FAILED`. В репозитории уже лежит готовый набор:

```
certs/russian_trusted_ca_bundle.pem   # корневой + выпускающий сертификаты
```

Агент подключает его автоматически. Обновить файлы можно так:

```powershell
curl.exe -o certs/russian_trusted_root_ca.pem "https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt"
curl.exe -o certs/russian_trusted_sub_ca.pem  "https://gu-st.ru/content/lending/russian_trusted_sub_ca_pem.crt"
```

Путь можно переопределить: `api.ca_bundle_file` или `GIGACHAT_CA_BUNDLE_FILE`.
Установка сертификатов в саму ОС тоже работает (см. `:doctor`).

## Зависимости

Полный список с версиями — в `requirements.txt`; тестовые — в `requirements-dev.txt`
(он подключает и основные). Состав продублирован в `pyproject.toml`, чтобы
требования видели IDE и другие инструменты.

| Пакет | Обязателен | Что даёт | Без него |
|---|---|---|---|
| `httpx` | да | OAuth-токен, `/chat/completions`, SSE-стриминг | агент не запустится |
| `certifi` | да | корневые сертификаты для проверки TLS | ставится и сам как зависимость `httpx`; указан явно, чтобы не полагаться на транзитивность |
| `rich` | нет | цветной вывод, markdown, спиннер | упрощённый текстовый вывод |
| `prompt_toolkit` | нет | поле ввода, история команд, подсветка | обычный `input()` без истории |
| `mcp` | нет | подключение MCP-серверов инструментов | агент работает без MCP |
| `pytest` | нет, только для тестов | запуск тестов | тесты не запускаются |

## Запуск

```powershell
python agent.py --doctor              # диагностика: зависимости, ключ, API, сертификаты
python agent.py                       # интерактивный режим в текущей папке
python agent.py -p D:\Dev\my_project  # агент для другого проекта
python agent.py -t "починить тесты"   # разовая задача
python agent.py --profile python      # роль Python-разработчика
python agent.py --model GigaChat-2-Max
```

## Команды в интерактивном режиме

`:help`, `:clear`, `:tokens`, `:context`, `:tools`, `:lint`, `:skills`,
`:profile`, `:profiles`, `:model`, `:stream`, `:mcp`, `:snapshots`, `:restore`,
`:auto`, `:plan`, `:cache`, `:log`, `:doctor`, `:config`, `:exit`.

## Структура

| Путь | Назначение |
|---|---|
| `agent.py` | точка входа, REPL, цикл «модель → функция → модель» |
| `gigachat_client.py` | OAuth-токен (обновление за 2 мин до истечения), `/chat/completions`, SSE-стриминг, сертификаты |
| `config.py` | чтение `agent.config.json`, переменные, пути |
| `tools/` | инструменты (файлы, поиск, shell, git, веб) и сервисы (`stack`, `cache`, `snapshot`, `linter`, `digest`, `loop_guard`) |
| `mcp_integration.py` | MCP-клиент |
| `skills_loader.py`, `plugins_loader.py` | навыки и плагины |
| `certs/` | корневые сертификаты НУЦ Минцифры |
| `tests/` | тесты |
| `pyproject.toml` | требование `requires-python` (3.11+) и метаданные |
| `requirements-dev.txt` | тестовые зависимости (подключает основные) |

## Настройка

Всё поведение задаётся в `agent.config.json`; модель GigaChat — `api.model`,
адрес — `api.base_url` (`https://api.giga.chat/v1`).

## Выбор модели

По умолчанию — **`GigaChat-3-Pro`**: всё, включая многофайловые задачи,
быстро и с меньшим расходом токенов (контекст 241K против ~481K у серии 2).

| Модель | Алиас | Контекст | Плюсы | Когда брать |
|---|---|---:|---|---|
| `GigaChat-3-Pro` | `pro` | 241K | баланс качества, скорости, расхода | **по умолчанию** |
| `GigaChat-3-Ultra` | `ultra` | 481K | флагман на рассуждениях | самые трудные задачи |
| `GigaChat-3-Lightning` | `fast` | 482K | самая быстрая | простые правки |
| `GigaChat-2-Max` | `max` | 487K |  | редко: медленнее, в тесте агента споткнулся |
| `GigaChat-2` | `lite` | 487K | ~250 млн токенов в фримиуме | много простых задач |

```powershell
python agent.py --model ultra       # на одну сессию
```

```
>>> :model pro      # прямо в сессии
>>> :model ultra
>>> :model list     # что доступно вашему ключу
```

Полоса `:context` и `:doctor` учитывают лимит выбранной модели автоматически
(`api.context_limit: "auto"`); процент не врёт при смене модели.

## Особенности GigaChat API

Четыре правила, на которых легко споткнуться (все проверены на живом API
и закрыты тестами в `tests/`):

1. `function_call.arguments` в истории — **JSON-объект**, не строка;
   строка → `400 invalid JSON syntax`.
2. `content` сообщения `function` — **JSON-объект строкой**; агент шлёт
   `{"result": "..."}`, иначе `422 invalid function result`.
3. Системный промпт — **только первым и только один**.
4. У вызова функции **обязан быть результат** в истории, с переносом
   `functions_state_id`.

Ещё: сообщения роли `function_in_progress` в стриминге — это прогресс встроенных
функций, а не текст ответа, их нужно пропускать. `GigaChat-2` не читает
изображения (`422 Model does not support image`) — используйте
`--model GigaChat-2-Max`; `expires_at` от OAuth приходит в миллисекундах.

## Тесты

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

## Ответственность

Агент меняет файлы в проекте и запускает команды. Опасные операции
(`write_file`, `edit_file`, `run_shell`, `delete_file`, `move_file`)
по умолчанию требуют подтверждения; перед правкой создаётся снапшот в
`.agent-cache/backups/`.
