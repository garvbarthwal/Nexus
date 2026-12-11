import time
from urllib.parse import quote

import httpx
import telebot

from app.services.document_service import DocumentDownloadError, DocumentTooLarge


class TelegramDocumentDownloader:
    def __init__(self, bot: telebot.TeleBot):
        self.bot = bot

    def __call__(self, file_id: str, max_bytes: int) -> bytes:
        try:
            file = self.bot.get_file(file_id)
            if file.file_size and file.file_size > max_bytes:
                raise DocumentTooLarge()
            path = file.file_path
            if not path or path.startswith("/") or ".." in path.split("/"):
                raise DocumentDownloadError()
            url = f"https://api.telegram.org/file/bot{self.bot.token}/{quote(path, safe='/')}"
            started = time.monotonic()
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        raise DocumentDownloadError()
                    data = bytearray()
                    for chunk in response.iter_bytes(chunk_size=65536):
                        if time.monotonic() - started > 30:
                            raise DocumentDownloadError()
                        data.extend(chunk)
                        if len(data) > max_bytes:
                            raise DocumentTooLarge()
                    return bytes(data)
        except DocumentTooLarge:
            raise
        except Exception:
            # HTTP and Telegram exceptions can contain credential-bearing URLs.
            raise DocumentDownloadError("Telegram download unavailable") from None
