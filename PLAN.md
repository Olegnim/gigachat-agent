# Пошаговый план создания проекта с GigaChat API

## 1. Анализ структуры исходного проекта (DeepSeek Agent)
- В рабочей папке D:\Dev\deepseek_agent отсутствует содержимое, но по README.md структура типового CLI-агента следующая:
  - Основной скрипт: agent.py
  - Зависимости в requirements.txt
  - Конфигурация: agent.config.json/.agent.config.json
  - Навыки и профили — отдельные SKILL.md или секции в конфиге
  - MCP-серверы через mcp_config.json
  - Интеграция VS Code при наличии расширения
  - Автолинт после правок файлов
  - Снапшоты для отката изменений

## 2. Выбор стека технологий
- Язык: Python 3.10+
- Веб-фреймворк: FastAPI (для HTTP API) либо Flask (если нужен минимальный REST)
- Клиент GigaChat API: официальный SDK или requests
- Хранение ключей: переменные окружения
- Тестирование: pytest + httpx
- Формат кода: black / isort / flake8/pycodestyle
- Документация: Sphinx или MkDocs
- CI/CD: GitHub Actions (Python версии, тесты, линтеры)

## 3. Настройка окружения
- Создать виртуальное окружение: python -m venv .venv; активировать его (.venv\Scripts\Activate.ps1 на Windows)
- Установить зависимости: pip install -r requirements.txt
- Добавить dev-зависимости: pip install -r requirements-dev.txt
- Определить переменную окружения GIGACHAT_API_KEY=ваш_ключ
- Проверить установку: python agent.py --doctor

## 4. Реализация взаимодействия с GigaChat API
- Получить доступ к GigaChat API и документацию по эндпоинтам
- Выбрать клиент: использовать официальный SDK или запросы напрямую
- Пример базовой интеграции:
    ```python
    import os
    from gigachat_sdk import Client
    
    client = Client(api_key=os.environ["GIGACHAT_API_KEY"])
    response = client.chat.completions.create(
        model="gigachat",
        messages=[{"role": "user", "content": "Привет!"}],
    )
    print(response.choices[0].message.content)
    ```
- Обработка ошибок: таймауты, повторные попытки, логирование
- Логика маршрутизации запросов между вашим приложением и GigaChat API

## 5. Тестирование
- Написать модульные тесты для клиента GigaChat API (mock-запросы)
- Интеграционные тесты: запуск реального запроса к тестовому эндпоинту
- Покрытие кода coverage
- Запуск тестов: pytest tests/
- Автоматизация: добавить pre-commit хуки для форматирования и линтинга

## 6. Дополнительные возможности
- Профилирование производительности запросов
- Кэширование ответов (Redis/MemoryCache)
- Мониторинг метрик (Prometheus/Grafana)
- Развёртывание: Docker-контейнеризация, docker-compose

Следуя этому плану, вы получите рабочий проект с интеграцией GigaChat API, готовый к расширению и автоматизации.