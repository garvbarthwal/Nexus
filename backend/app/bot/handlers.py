import logging
from uuid import UUID

import telebot
from telebot import util
from telebot.types import CallbackQuery, Message

from app.bot.client import TelegramSender
from app.bot.normalization import normalize_message
from app.services.message_service import MessageService

logger = logging.getLogger("nexus.handlers")


def register_handlers(bot: telebot.TeleBot, service: MessageService) -> None:
    sender = TelegramSender(bot, service)

    def incoming(message: Message) -> None:
        try:
            normalized = normalize_message(message)
            if normalized is not None:
                sender.deliver(service.process(normalized))
        except Exception as error:
            logger.error("incoming_processing_failed", extra={"fields": {"error_type": type(error).__name__}})
            # Stop before getUpdates acknowledges this batch. A restart can replay it.
            bot.stop_polling()

    bot.register_message_handler(incoming, commands=["start", "help", "history", "clear", "memories", "reminders", "cancel", "timezone",
                                                    "register", "profile", "skip", "cancel_registration"])
    content_types = list(dict.fromkeys(util.content_type_media + util.content_type_service + ["unknown", None]))
    # Telebot stops at the first matching handler unless ContinueHandling is returned.
    bot.register_message_handler(incoming, func=lambda message: True, content_types=content_types)

    @bot.callback_query_handler(func=lambda call: True)
    def callback(call: CallbackQuery) -> None:
        answer = "Unsupported action"
        outgoing = []
        try:
            if call.message is None or call.message.chat.type != "private" or call.from_user is None:
                raise PermissionError("This action requires your private conversation")
            action, value = (call.data or "").split(":", 1)
            if action not in {"clear", "cancel"}:
                raise ValueError("Unknown callback")
            outgoing = service.confirm_clear(UUID(value), call.from_user.id, call.message.chat.id, cancel=action == "cancel")
            answer = "Cancelled" if action == "cancel" else "Stored history deleted"
        except PermissionError as error:
            answer = str(error)
        except ValueError:
            answer = "Invalid confirmation"
        except Exception as error:
            logger.error("callback_processing_failed", extra={"fields": {"error_type": type(error).__name__}})
            answer = "Unable to complete the action. Please try again."
        try:
            bot.answer_callback_query(call.id, answer)
        except Exception:
            logger.warning("callback_answer_failed")
        sender.deliver(outgoing)
