# GigaChat SDK skill loading
from gigachat_sdk import load_skills_for_stack as _load_skills

def load_skills_for_stack(path: str, tags: set[str], only: list[str] | None = None) -> dict[str, str]:
    return _load_skills(path, tags=tags, only=only)