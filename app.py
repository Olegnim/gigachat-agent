# Минимальный пример взаимодействия с GigaChat API
import os
from dotenv import load_dotenv
load_dotenv()  # Load environment variables from .env file
API_KEY = os.getenv("GIGACHAT_API_KEY", "YOUR_API_KEY")