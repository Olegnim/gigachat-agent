"""
Защита от зацикливания: модель повторяет один и тот же вызов.

Считает одинаковые (имя, аргументы, результат) вызовы подряд. После
`repeat_limit` повторов предупреждает (WARN), после следующего — останавливает
сессию (STOP), чтобы не сжечь токены на бесконечный цикл.
"""

from __future__ import annotations

import hashlib
import json

OK = "ok"
WARN = "warn"
STOP = "stop"


def describe_call(name: str, args: dict, limit: int = 120) -> str:
    """Короткое описание вызова для сообщений."""
    try:
        text = json.dumps(args, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(args)
    if len(text) > limit:
        text = text[:limit] + "..."
    return f"{name}({text})"


class LoopGuard:
    """Счётчик повторов одного и того же действия."""

    def __init__(self, repeat_limit: int = 3):
        self.repeat_limit = max(1, int(repeat_limit))
        self._signature: str | None = None
        self._count = 0
        self._last: tuple[str, dict] | None = None

    def reset(self) -> None:
        self._signature = None
        self._count = 0
        self._last = None

    @staticmethod
    def _signature_of(name: str, args: dict, result: str) -> str:
        payload = json.dumps(
            {"name": name, "args": args, "result": result[:2000]},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        return hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()

    def observe(self, name: str, args: dict, result: str) -> str:
        """OK / WARN / STOP после очередного вызова инструмента."""
        signature = self._signature_of(name, args, result)
        self._last = (name, args)
        if signature == self._signature:
            self._count += 1
        else:
            self._signature = signature
            self._count = 1
        if self._count > self.repeat_limit + 1:
            return STOP
        if self._count > self.repeat_limit:
            return WARN
        return OK

    def warning(self, name: str, args: dict) -> str:
        return (
            f"Повтор: вызов {describe_call(name, args)} уже дал такой же "
            f"результат {self._count} раз(а). Смени подход: другой инструмент, "
            "другие аргументы или другой путь в файле."
        )

    def message(self, name: str, args: dict) -> str:
        return (
            f"Останавливаюсь: вызов {describe_call(name, args)} повторяется "
            f"{self._count} раз с одинаковым результатом. Похоже на цикл. "
            "Уточни задачу или скажи, что делать иначе."
        )


def default_guard(settings: dict | None = None) -> LoopGuard:
    """LoopGuard с настройками из конфига (agent.loop_guard)."""
    settings = settings or {}
    if not settings.get("enabled", True):
        return _DisabledGuard()
    try:
        limit = int(settings.get("repeat_limit", 3) or 3)
    except (TypeError, ValueError):
        limit = 3
    return LoopGuard(limit)


class _DisabledGuard(LoopGuard):
    def observe(self, name: str, args: dict, result: str) -> str:  # noqa: ARG002
        return OK
