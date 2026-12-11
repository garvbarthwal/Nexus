import json
from unittest.mock import Mock
from uuid import uuid4

import httpx
from openai import OpenAI, APITimeoutError
import pytest

from app.bot.normalization import normalize_message
from app.schemas.memory import GeneratedTurn, MemoryFact
from app.schemas.message import NormalizedMessage
from app.services.openai_response_service import AIUnavailable, OpenAIResponseService


def normalized(telegram_message, text="My name is Garv"):
    return NormalizedMessage(**normalize_message(telegram_message(text_content=text)).model_dump(),
                             user_id=uuid4(), conversation_id=uuid4())


def test_real_sdk_request_and_structured_response(settings, telegram_message):
    source_id = uuid4()
    fact = MemoryFact(subject="user", relation="name", object="Garv", source_message_id=source_id, evidence="My name is Garv")
    turn = GeneratedTurn(reply="Nice to meet you, Garv!", facts=[fact])
    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "resp_test", "object": "response", "created_at": 1, "status": "completed", "model": settings.openai_model,
            "output": [{"id": "msg_test", "type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": turn.model_dump_json(), "annotations": []}]}],
        })
    with OpenAI(api_key="sk-test-only", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        service = OpenAIResponseService(settings, client)
        result = service.generate_turn(Mock(), normalized(telegram_message), [], message_id=source_id, memories=[])
    assert result.reply == "Nice to meet you, Garv!" and result.facts == [fact]
    assert requests[0]["store"] is False
    assert requests[0]["text"]["format"]["type"] == "json_schema"
    assert requests[0]["text"]["format"]["strict"] is True
    assert requests[0]["reasoning"]["effort"] == "low"
    payload = json.loads(requests[0]["input"][0]["content"])
    assert "telegram_user_id" not in payload and "user_id" not in payload


def test_unattributed_or_fabricated_evidence_rejected(settings, telegram_message):
    source_id = uuid4()
    client = Mock()
    client.responses.parse.return_value = Mock(status="completed", output_parsed=GeneratedTurn(reply="Hi!", facts=[
        MemoryFact(subject="user", relation="name", object="Alice", source_message_id=uuid4(), evidence="My name is Alice"),
        MemoryFact(subject="user", relation="name", object="Alice", source_message_id=source_id, evidence="My name is Alice"),
    ]))
    result = OpenAIResponseService(settings, client).generate_turn(Mock(), normalized(telegram_message), [],
                                                                message_id=source_id, memories=[])
    assert result.facts == []


@pytest.mark.parametrize("status,parsed", [("incomplete", None), ("completed", None)])
def test_incomplete_and_refused_output(settings, telegram_message, status, parsed):
    client = Mock()
    client.responses.parse.return_value = Mock(status=status, output_parsed=parsed)
    with pytest.raises(AIUnavailable):
        OpenAIResponseService(settings, client).generate_turn(Mock(), normalized(telegram_message), [],
                                                            message_id=uuid4(), memories=[])


def test_timeout_is_sanitized(settings, telegram_message):
    client = Mock()
    client.responses.parse.side_effect = APITimeoutError(request=httpx.Request("POST", "https://example.com/secret"))
    with pytest.raises(AIUnavailable) as error:
        OpenAIResponseService(settings, client).generate_turn(Mock(), normalized(telegram_message), [],
                                                            message_id=uuid4(), memories=[])
    assert "secret" not in str(error.value)
    assert client.responses.parse.call_count == 1


def test_payload_budget_and_forwarded_sources(settings, telegram_message):
    settings = settings.model_copy(update={"ai_context_char_limit": 4000})
    service = OpenAIResponseService(settings, Mock())
    message = normalized(telegram_message, "\x00" * 8000)
    message.attachment_metadata["forward_origin"] = {"type": "hidden_user"}
    payload, sources = service._payload(message, [], [], uuid4())
    assert len(json.dumps(payload, ensure_ascii=False)) <= 4000
    assert sources == {}
