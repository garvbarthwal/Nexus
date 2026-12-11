from collections.abc import Sequence

from app.models import Message


def split_text(text: str, max_units: int = 4000) -> list[str]:
    """Conservatively count UTF-16 units and never split a Unicode character."""
    chunks: list[str] = []
    current: list[str] = []
    units = 0
    for character in text:
        size = 2 if ord(character) > 0xFFFF else 1
        if units + size > max_units:
            chunks.append("".join(current))
            current, units = [], 0
        current.append(character)
        units += size
    if current:
        chunks.append("".join(current))
    return chunks


def format_history(messages: Sequence[Message]) -> str:
    if not messages:
        return "No previous conversation history is stored yet."
    lines = ["Your latest messages (oldest first):"]
    for message in messages:
        label = "You" if message.role == "user" else "Nexus"
        body = message.content or message.caption or f"[{message.content_type}]"
        lines.append(f"{message.created_at:%Y-%m-%d %H:%M:%S} UTC — {label}: {body}")
    return "\n\n".join(lines)
