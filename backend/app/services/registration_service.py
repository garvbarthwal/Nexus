import re

from app.db.base import utcnow
from app.models import User
from app.schemas.message import NormalizedMessage

SKIP_BUTTON = "Skip"
LEAVE_BUTTON = "Finish later"
EDIT_BUTTONS = {"Edit name": "name", "Edit address": "address", "Edit gender": "gender"}
PROFILE_BUTTON = "View profile"
CANCEL_EDIT_BUTTON = "Cancel edit"

PROMPTS = {
    "name": "Tell me your name.\n\nEnter just the name you'd like me to use, or tap Skip.",
    "address": "Tell me your address.\n\nA city or area is enough, or tap Skip.",
    "gender": "What is your gender?\n\nChoose an option, type your answer, or tap Skip.",
}


class RegistrationService:
    @staticmethod
    def prompt(user: User) -> tuple[str, str]:
        step = user.registration_step
        if step.startswith("edit_"):
            field = step.removeprefix("edit_")
            hint = " Enter just the name you'd like me to use." if field == "name" else ""
            return (f"Enter your new {field}.{hint}\n\nTap Skip or Cancel edit to keep the current value.",
                    f"registration_{step}")
        return PROMPTS[step], f"registration_{step}"

    def start(self, user: User, *, restart: bool = False) -> tuple[str, str]:
        if restart or user.registration_step is None:
            user.registration_step = "name"
        return self.prompt(user)

    def handle(self, user: User, incoming: NormalizedMessage) -> tuple[str, str] | None:
        text = (incoming.content or "").strip()
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""
        if command == "/register":
            return self.start(user, restart=True)
        direct = incoming.content_type == "text" and not any(key.startswith("forward_") for key in incoming.attachment_metadata)
        if command == "/profile" or (direct and text == PROFILE_BUTTON):
            user.registration_step = None
            return self.profile(user), "registration_profile"
        if direct and text in EDIT_BUTTONS:
            user.registration_step = "edit_" + EDIT_BUTTONS[text]
            return self.prompt(user)
        if command == "/cancel_registration":
            user.registration_step = None
            return "Registration closed. Answers already saved are kept. Use /register to edit your profile.", "registration_cancelled"
        if command == "/skip" and user.registration_step is None:
            return "No registration form is open. Use /register to start.", "registration_cancelled"
        if user.registration_step is None or (command.startswith("/") and command != "/skip"):
            return None
        prompt, kind = self.prompt(user)
        if not direct:
            return "Please type your answer directly.\n\n" + prompt, kind
        editing = user.registration_step.startswith("edit_")
        field = user.registration_step.removeprefix("edit_")
        if editing and text == CANCEL_EDIT_BUTTON:
            user.registration_step = None
            return "Edit cancelled.\n\n" + self.profile(user), "registration_profile"
        if text == LEAVE_BUTTON:
            user.registration_step = None
            return "Registration closed. Answers already saved are kept. Use /register to edit your profile.", "registration_cancelled"
        skipped = command == "/skip" or text == SKIP_BUTTON
        limit = {"name": 100, "address": 500, "gender": 80}[field]
        if not skipped and (not text or len(text) > limit or any(ord(char) < 32 and char != "\n" for char in text)):
            return f"Please enter 1–{limit} characters without control characters.\n\n" + prompt, kind
        if field == "name" and not skipped and ("\n" in text or re.match(
                r"^(?:my name is|i am|i'm|call me|please call me)\b", text, re.IGNORECASE)):
            return "Please send just your name, for example Garv, rather than a sentence.\n\n" + prompt, kind
        attribute = "display_name" if field == "name" else field
        if field == "name" and (not editing or not skipped):
            user.profile_name_updated_at = incoming.timestamp
            user.profile_name_message_id = incoming.telegram_message_id
        if editing:
            if not skipped:
                setattr(user, attribute, text)
            user.registration_step = None
            result = "No changes made." if skipped else f"Your {field} is updated."
            return result + "\n\n" + self.profile(user), "registration_profile"
        setattr(user, attribute, None if skipped else text)
        if user.registration_step == "gender":
            user.registration_step = None
            user.registration_completed_at = utcnow()
            return "Your profile is saved. You can now chat with Nexus or schedule a reminder. Tap View profile to change any detail.", "registration_done"
        user.registration_step = "address" if user.registration_step == "name" else "gender"
        return self.prompt(user)

    @staticmethod
    def profile(user: User) -> str:
        return (f"Your Nexus profile\n\nName: {user.display_name or 'Not provided'}\n"
                f"Address: {user.address or 'Not provided'}\nGender: {user.gender or 'Not provided'}\n\n"
                "Choose a field below to update it. Use /clear to delete your profile, history, memories, and reminders.")

    @staticmethod
    def clear(user: User) -> None:
        user.display_name = user.address = user.gender = user.registration_step = None
        user.registration_completed_at = None
        user.profile_name_updated_at = None
        user.profile_name_message_id = None
