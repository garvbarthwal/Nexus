from collections.abc import Sequence
from uuid import UUID

from app.schemas.memory import GeneratedTurn, MemoryEdgeResponse
from app.schemas.message import MessageResponse, NormalizedMessage
from app.schemas.user import UserResponse


class ResponseService:
    def generate_turn(self, user: UserResponse, incoming_message: NormalizedMessage,
                      conversation_history: Sequence[MessageResponse], *, message_id: UUID,
                      memories: Sequence[MemoryEdgeResponse]) -> GeneratedTurn:
        return GeneratedTurn(reply=self.generate_response(user, incoming_message, conversation_history), facts=[])

    def generate_response(self, user: UserResponse, incoming_message: NormalizedMessage,
                          conversation_history: Sequence[MessageResponse]) -> str:
        responses = {
            "text": "Your message has been stored successfully. AI conversation isn't configured yet; "
                    "add OPENAI_API_KEY to Nexus's .env and restart the worker.",
            "document": "Your document record is saved. Reading its contents requires the document reader.",
            "photo": "Your image record is saved. Image analysis is not supported yet; paste any text you want me to use.",
            "voice": "Your voice note record is saved. Transcription is not supported yet; please send the words as text.",
            "audio": "Your audio record is saved. Transcription is not supported yet; please send the words as text.",
            "video": "Your video record is saved. Video analysis is not supported yet.",
            "sticker": "Your sticker has been registered successfully.",
            "location": "Your location has been registered successfully.",
            "contact": "Your contact has been registered successfully.",
        }
        return responses.get(incoming_message.content_type, "Your message has been registered successfully.")
