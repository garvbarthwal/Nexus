import logging
import time
from collections.abc import Callable
from typing import Any

import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove

from app.config import Settings
from app.services.message_service import MessageService, OutgoingMessage
from app.services.registration_service import CANCEL_EDIT_BUTTON, EDIT_BUTTONS, LEAVE_BUTTON, PROFILE_BUTTON, SKIP_BUTTON

logger = logging.getLogger("nexus.telegram")


class PollingExceptionHandler(telebot.ExceptionHandler):
    def handle(self, exception: Exception) -> bool:
        fields: dict[str, Any] = {"error_type": type(exception).__name__}
        if isinstance(exception, ApiTelegramException):
            fields["telegram_error_code"] = exception.error_code
        logger.warning("polling_error", extra={"fields": fields})
        return False


def create_bot(settings: Settings) -> telebot.TeleBot:
    settings.require_bot()
    return telebot.TeleBot(settings.telegram_bot_token.get_secret_value(), threaded=False, parse_mode=None,
                           exception_handler=PollingExceptionHandler())


class TelegramSender:
    def __init__(self, bot: telebot.TeleBot, service: MessageService, sleep: Callable[[float], None] = time.sleep):
        self.bot = bot
        self.service = service
        self.sleep = sleep

    def deliver(self, outgoing: list[OutgoingMessage]) -> None:
        for message in outgoing:
            markup = None
            if message.kind == "clear_request":
                markup = InlineKeyboardMarkup()
                markup.add(InlineKeyboardButton("Delete stored history", callback_data=f"clear:{message.id.hex}"),
                           InlineKeyboardButton("Cancel", callback_data=f"cancel:{message.id.hex}"))
            elif message.kind in {"registration_name", "registration_address", "registration_gender",
                                  "registration_edit_name", "registration_edit_address", "registration_edit_gender"}:
                markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
                if message.kind in {"registration_gender", "registration_edit_gender"}:
                    markup.row("Male", "Female", "Non-binary")
                    markup.row("Prefer not to say")
                markup.row(SKIP_BUTTON, CANCEL_EDIT_BUTTON if "_edit_" in message.kind else LEAVE_BUTTON)
            elif message.kind == "registration_profile":
                markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
                markup.row(*EDIT_BUTTONS)
            elif message.kind == "registration_done":
                markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
                markup.row(PROFILE_BUTTON)
            elif message.kind.startswith("registration_") or message.kind in {"welcome", "clear_result"}:
                markup = ReplyKeyboardRemove()
            try:
                result = self._send(message, markup)
            except Exception as error:
                reason = "telegram_rejected" if isinstance(error, ApiTelegramException) and error.error_code < 500 else "delivery_unknown"
                logger.warning("outgoing_send_failed", extra={"fields": {"message_id": str(message.id), "reason": reason}})
                self._record(message, "failed", error=reason)
            else:
                self._record(message, "sent", telegram_message_id=result.message_id)

    def _send(self, message: OutgoingMessage,
              markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | ReplyKeyboardRemove | None) -> Message:
        for attempt in range(3):
            try:
                return self.bot.send_message(message.chat_id, message.text, reply_markup=markup)
            except ApiTelegramException as error:
                retry_after = error.result_json.get("parameters", {}).get("retry_after")
                if error.error_code != 429 or not isinstance(retry_after, (int, float)) or not 0 <= retry_after <= 30 or attempt == 2:
                    raise
                self.sleep(retry_after + 0.1)
        raise RuntimeError("Send attempts exhausted")

    def _record(self, message: OutgoingMessage, status: str, telegram_message_id: int | None = None,
                error: str | None = None) -> None:
        try:
            if error is not None:
                self.service.mark_delivery(message.id, status, error=error)
            else:
                self.service.mark_delivery(message.id, status, telegram_message_id=telegram_message_id)
        except Exception:
            logger.error("delivery_status_not_saved", extra={"fields": {"message_id": str(message.id), "attempted_status": status}})
