import os
import sys
import argparse
import asyncio
import json
import shutil
from pathlib import Path

# SDK гигачата (установить через pip install gigachat-sdk)
try:
    from gigachat_sdk import GigaChat
except ImportError as e:
    sys.exit("".join([
        "Ошибка: не удалось импортировать gigachat-sdk — установите пакет через `pip install -r requirements.txt`\n",
        str(e),
    ]))

client: GigaChat | None = None

def _get_client() -> GigaChat:
    global client
    if client is None:
        api_key = os.environ.get("GIGACHAT_API_KEY") or (
            Path(__file__).parent.parent / ".agent.config.json"  # проектный конфиг выше агентского
        ).read_text(encoding="utf-8").json().get("api", {}).get("api_key")
        if not api_key:
            env_name = os.environ.get("GIGACHAT_API_KEY_ENV", "GIGACHAT_API_KEY")
            raise RuntimeError(f"API-ключ не найден ({env_name} или agent.config.json.api.key).")
        try:
            client = GigaChat(api_key)
        except Exception as exc:
            raise RuntimeError(f"Невозможно создать клиента GigaChat: {exc}")
    return client
