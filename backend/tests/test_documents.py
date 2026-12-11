from io import BytesIO
import json
from threading import Event
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from sqlalchemy import select

from app.models import Message
from app.schemas.memory import GeneratedTurn
from app.services.document_service import DocumentService
from app.services.message_service import MessageService
from app.services.openai_response_service import OpenAIResponseService
from tests.test_integration import incoming


def docx(text="Project Nexus stores reminders."):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return output.getvalue()


def pdf(*, encrypted=False, text=True):
    writer = PdfWriter()
    page = writer.add_blank_page(300, 300)
    if text:
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 100 Td (Project Nexus stores reminders.) Tj ET")
        page[NameObject("/Contents")] = stream
    if encrypted:
        writer.encrypt("test-password")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def upload(number=1, name="report.docx", user_id=101, caption=None):
    return incoming(number, user_id=user_id).model_copy(update={
        "content_type": "document", "content": None, "caption": caption, "file_id": f"file-{user_id}-{number}",
        "attachment_metadata": {"attachment": {"file_name": name, "file_size": 200}},
    })


@pytest.mark.parametrize("name,data,status", [
    ("report.docx", docx(), "ready"), ("report.txt", b"Project Nexus stores reminders.", "ready"),
    ("report.pdf", pdf(), "ready"), ("locked.pdf", pdf(encrypted=True), "encrypted"),
    ("scan.pdf", pdf(text=False), "no_text"), ("broken.pdf", b"not a pdf", "invalid_file"),
    ("old.doc", b"old file", "unsupported"),
])
def test_real_bounded_parser(settings, name, data, status):
    download = Mock(return_value=data)
    service = DocumentService(settings, download)
    result = service.read(SimpleNamespace(metadata={"attachment": {"file_name": name}}, file_id="test-file"))
    assert result["status"] == status
    if status == "ready":
        assert "Nexus" in result["text"]
    if status == "unsupported":
        download.assert_not_called()


def test_file_size_and_extraction_limits(settings):
    download = Mock(return_value=b"x" * 1500)
    service = DocumentService(settings.model_copy(update={"document_max_bytes": 1024}), download)
    message = SimpleNamespace(metadata={"attachment": {"file_name": "file.txt", "file_size": 5000}}, file_id="test")
    assert service.read(message)["status"] == "too_large"
    download.assert_not_called()
    message.metadata["attachment"].pop("file_size")
    assert service.read(message)["status"] == "too_large"
    service = DocumentService(settings.model_copy(update={"document_max_chars": 1000}), download)
    result = service.read(message)
    assert len(result["text"]) == 1000 and result["truncated"]


@pytest.mark.integration
def test_document_summary_persists_reuses_text_and_replies_to_selected_file(sessions, settings):
    downloader = Mock(return_value=docx())
    client = Mock()
    client.responses.parse.return_value = Mock(status="completed", output_parsed=GeneratedTurn(reply="Summary of report.docx: Nexus stores reminders.", facts=[]))
    service = MessageService(sessions, settings, OpenAIResponseService(settings, client), DocumentService(settings, downloader))
    first = upload()
    assert "extracted its text" in service.process(first)[0].text
    assert service.process(first) == []
    client.responses.parse.assert_not_called()
    service.process(upload(2, "second.txt"))
    restarted = MessageService(sessions, settings, OpenAIResponseService(settings, client), DocumentService(settings, downloader))
    response = restarted.process(incoming(3, content="Summarise this", attachment_metadata={"reply_to_message": {"message_id": 1}}))[0]
    assert "Nexus" in response.text
    payload = json.loads(client.responses.parse.call_args.kwargs["input"][0]["content"])
    assert payload["document"]["filename"] == "report.docx"
    assert "Nexus stores reminders" in payload["document"]["text"]
    assert downloader.call_count == 2
    with sessions() as session:
        document = session.scalar(select(Message).where(Message.telegram_message_id == 1))
        assert document.message_metadata["extraction"]["status"] == "ready"


@pytest.mark.integration
def test_vague_summary_uses_latest_document_and_isolates_users(sessions, settings):
    downloader = Mock(side_effect=lambda file_id, limit: (b"Private second user" if "202" in file_id else b"Own document"))
    client = Mock()
    client.responses.parse.return_value = Mock(status="completed", output_parsed=GeneratedTurn(reply="Summary", facts=[]))
    service = MessageService(sessions, settings, OpenAIResponseService(settings, client), DocumentService(settings, downloader))
    service.process(upload(name="own.txt"))
    service.process(upload(name="private.txt", user_id=202))
    service.process(incoming(2, content="Summarise this"))
    payload = json.loads(client.responses.parse.call_args.kwargs["input"][0]["content"])
    assert payload["document"]["text"] == "Own document"
    assert "Private second user" not in str(payload)


@pytest.mark.integration
def test_unsupported_file_does_not_loop_or_call_ai(sessions, settings):
    client = Mock()
    service = MessageService(sessions, settings, OpenAIResponseService(settings, client), DocumentService(settings, Mock()))
    assert "format is not supported" in service.process(upload(name="old.doc"))[0].text
    assert "format is not supported" in service.process(incoming(2, content="Summarise this"))[0].text
    client.responses.parse.assert_not_called()


@pytest.mark.integration
def test_clear_during_document_read_cannot_restore_data(sessions, settings):
    started, release = Event(), Event()
    def download(*args):
        started.set()
        assert release.wait(5)
        return b"Document text"
    service = MessageService(sessions, settings, documents=DocumentService(settings, download))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.process, upload(name="test.txt"))
        assert started.wait(5)
        try:
            confirmation = service.process(incoming(2, content="/clear"))[0]
            service.confirm_clear(confirmation.id, 101, 101)
        finally:
            release.set()
        assert future.result() == []
    with sessions() as session:
        assert session.scalar(select(Message).where(Message.content_type == "document")) is None
