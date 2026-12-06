# GigaChat SDK plugins loading
from gigachat_sdk import load_plugins as _load_plugins

class PluginLoadResult:
    def __init__(self, tools=None, handlers=None, dangerous=None, errors=None):
        self.tools = tools or []
        self.handlers = handlers or {}
        self.dangerous = set(dangerous or [])
        self.errors = list(errors or [])

def load_plugins(reserved: set) -> PluginLoadResult:
    return _load_plugins(reserved=reserved)