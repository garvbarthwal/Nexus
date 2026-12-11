"""Compatibility configuration; secrets now come from the environment."""
import os

from dotenv import load_dotenv

load_dotenv()
API_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
