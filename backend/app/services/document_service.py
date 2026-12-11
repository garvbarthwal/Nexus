from collections.abc import Callable
import json
from pathlib import PurePosixPath
import re
import subprocess
import sys

from app.config import Settings
from app.schemas.message import MessageResponse


class DocumentDownloadError(RuntimeError):
    pass


class DocumentTooLarge(DocumentDownloadError):
    pass


def wants_document(text: str) -> bool:
    if re.search(r"\b(?:chat|conversation|messages|our discussion)\b", text, re.IGNORECASE):
        return False
    return bool(re.search(r"\b(?:summari[sz]e|summary|document|pdf|docx|file|resume|cv)\b", text, re.IGNORECASE))


def filename(message: MessageResponse) -> str:
    return str(message.metadata.get("attachment", {}).get("file_name") or "document")[:255]


class DocumentService:
    def __init__(self, settings: Settings, download: Callable[[str, int], bytes]):
        self.settings = settings
        self.download = download

    def read(self, message: MessageResponse) -> dict:
        attachment = message.metadata.get("attachment", {})
        suffix = PurePosixPath(filename(message)).suffix.lower().lstrip(".")
        mime = attachment.get("mime_type", "")
        kind = suffix or {"application/pdf": "pdf", "text/plain": "txt",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}.get(mime)
        if kind not in {"pdf", "docx", "txt"}:
            return {"status": "unsupported"}
        size = attachment.get("file_size")
        if isinstance(size, int) and size > self.settings.document_max_bytes:
            return {"status": "too_large"}
        if not message.file_id:
            return {"status": "download_failed"}
        try:
            data = self.download(message.file_id, self.settings.document_max_bytes)
            if len(data) > self.settings.document_max_bytes:
                return {"status": "too_large"}
            result = subprocess.run(
                [sys.executable, "-m", "app.services.document_parser", kind, str(self.settings.document_max_chars)],
                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False,
                # The parser needs no credentials, proxy settings, or database configuration.
                env={"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
            )
            if result.returncode != 0:
                return {"status": "too_complex"}
            return json.loads(result.stdout)
        except DocumentTooLarge:
            return {"status": "too_large"}
        except subprocess.TimeoutExpired:
            return {"status": "too_complex"}
        except Exception:
            return {"status": "download_failed"}


def document_notice(name: str, result: dict, max_bytes: int) -> str:
    status = result.get("status")
    if status == "ready":
        partial = " Only the first part was extracted because of size/page limits." if result.get("truncated") else ""
        return f'I received "{name}" and extracted its text.{partial} Reply to the file with “Summarise this” or ask a question about it.'
    reasons = {
        "unsupported": "This file format is not supported. Please use DOCX, a text-based PDF, or TXT.",
        "too_large": f"This file exceeds the {max_bytes / 1_000_000:g} MB reading limit. Please send a smaller file or paste an excerpt.",
        "encrypted": "This PDF is encrypted. Please provide an unencrypted copy or paste the text.",
        "no_text": "I couldn't find readable text. Scanned pages and images need OCR, which is not supported yet. Please paste the text.",
        "invalid_file": "I couldn't read the file's contents. It may be damaged or use an unsupported encoding. Please paste the text or export a new copy.",
        "too_complex": "This document exceeded the safe processing limits. Please send a smaller document or paste an excerpt.",
        "download_failed": "I couldn't download it from Telegram right now. Ask me to summarise it again to retry; you don't need to upload it again.",
        "not_configured": "Document reading is not configured in this process. Restart the bot with the latest code, or paste the text.",
    }
    return f'I have a record of "{name}", but its contents are not available for a summary. ' + reasons.get(status, reasons["invalid_file"])
