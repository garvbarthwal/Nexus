import pytest

from app.bot.normalization import normalize_message


def test_text_links_and_forwarding(telegram_message):
    message = telegram_message(text_content="https://example.com", entities=[{"type": "url", "offset": 0, "length": 19}],
                               forward_origin={"type": "hidden_user", "sender_user_name": "Sender", "date": 1750000000})
    result = normalize_message(message)
    assert result.content == "https://example.com"
    assert result.telegram_user_id == result.telegram_chat_id == 101
    assert result.timestamp.utcoffset().total_seconds() == 0
    assert result.attachment_metadata["forward_origin"]["type"] == "hidden_user"
    assert result.attachment_metadata["entities"][0]["type"] == "url"


@pytest.mark.parametrize("kind,extra", [
    ("document", {"file_name": "report.pdf", "mime_type": "application/pdf"}),
    ("audio", {"duration": 4, "file_name": "song.mp3", "mime_type": "audio/mpeg"}),
    ("voice", {"duration": 4, "mime_type": "audio/ogg"}),
    ("video", {"duration": 4, "width": 20, "height": 30}),
    ("sticker", {"type": "regular", "width": 20, "height": 30, "is_animated": False, "is_video": False}),
])
def test_attachments(telegram_message, kind, extra):
    attachment = {"file_id": "file-id", "file_unique_id": "unique-id", "file_size": 4096, **extra}
    result = normalize_message(telegram_message(text_content=None, caption="A caption", **{kind: attachment}))
    assert result.content_type == kind
    assert result.file_id == "file-id"
    assert result.file_unique_id == "unique-id"
    assert result.caption == "A caption"
    assert result.attachment_metadata["attachment"] == attachment


def test_largest_photo_and_all_sizes(telegram_message):
    photos = [{"file_id": "small", "file_unique_id": "s", "width": 10, "height": 10},
              {"file_id": "large", "file_unique_id": "l", "width": 100, "height": 100}]
    result = normalize_message(telegram_message(text_content=None, photo=photos))
    assert result.file_id == "large"
    assert len(result.attachment_metadata["photo_sizes"]) == 2


@pytest.mark.parametrize("kind,payload", [
    ("location", {"latitude": 12.34, "longitude": 56.78}),
    ("contact", {"phone_number": "12345", "first_name": "Contact"}),
])
def test_structured_content(telegram_message, kind, payload):
    result = normalize_message(telegram_message(text_content=None, **{kind: payload}))
    assert result.attachment_metadata[kind] == payload


def test_unsupported_payload_is_retained(telegram_message):
    result = normalize_message(telegram_message(text_content=None, dice={"emoji": "🎲", "value": 4}))
    assert result.content_type == "other"
    assert result.attachment_metadata["payload"]["dice"]["value"] == 4


def test_non_private_and_bot_senders_ignored(telegram_message):
    assert normalize_message(telegram_message(chat={"id": -5, "type": "group"})) is None
    message = telegram_message()
    message.from_user.is_bot = True
    assert normalize_message(message) is None
