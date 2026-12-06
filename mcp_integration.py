"api_key_env": "GIGACHAT_API_KEY",
        "base_url": "https://api.gigachat.ru",
        "model": "gigachat-pro",
        "temperature": 0.2,
        "context_limit": 65536,
        # Thinking mode (https://api.gigachat.ru/docs/thinking_mode):
        # перед ответом модель выдаёт цепочку рассуждений (reasoning_content).
        "thinking": True,
        # Усилие рассуждения: none / low / high / max. none = thinking выключен.
        "reasoning_effort": "high",
        # Лимит токенов ответа. 0 = значение по умолчанию API
        "max_tokens": 0,
        # nucleus sampling: 0 = не передавать. У gigachat-pro действует только
        "top_p": 0,
        # Стриминг (stream=true): ответ печатается по мере генерации.
        "stream": False,