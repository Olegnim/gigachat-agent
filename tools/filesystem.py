from pathlib import Path
from typing import Dict, Any

def project_outline(project_root: Path, depth: int = 2) -> str:
    """
    Возвращает текстовое дерево проекта до указанной глубины.
    Это упрощенная версия для запуска агента.
    """
    lines = []
    root = Path(project_root)
    
    if not root.exists():
        return f"Директория не найдена: {root}"

    def walk(dir_path: Path, current_depth: int):
        if current_depth > depth:
            return
        
        try:
            items = sorted(list(dir_path.iterdir()), key=lambda x: (x.is_file(), x.name.lower()))
        except PermissionError:
            return

        for item in items:
            prefix = "├── " if current_depth <= depth else "│   "
            if item.is_dir():
                lines.append(f"{'│   ' * (current_depth - 1)}{prefix}{item.name}/")
                walk(item, current_depth + 1)
            else:
                lines.append(f"{'│   ' * (current_depth - 1)}{prefix}{item.name}")

    lines.append(str(root) + "/")
    walk(root, 1)
    return "\n".join(lines)

# Заглушки для других функций, которые могут быть импортированы
def detect_tags(project_root: Path):
    return set()

def stack_summary(project_root: Path):
    return "undefined"

# Словарь для импорта через from tools.filesystem import ...
__all__ = ["project_outline", "detect_tags", "stack_summary"]