"""Saytdagi xatolar: mashina uchun `code` va foydalanuvchi uchun aniq o'zbekcha xabar."""

from __future__ import annotations


class WebError(Exception):
    code = "INTERNAL"
    status = 500
    default_message = "Kutilmagan ichki xatolik. Birozdan keyin qayta urinib ko'ring."

    def __init__(self, message: str | None = None, *, code: str | None = None, status: int | None = None,
                 detail: str | None = None):
        self.message = message or self.default_message
        if code:
            self.code = code
        if status:
            self.status = status
        self.detail = detail
        super().__init__(detail or self.message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class BotUnavailableError(WebError):
    code = "BACKEND_UNAVAILABLE"
    status = 503
    default_message = "Video xizmati (bot backend) hozir ishlamayapti. Birozdan keyin qayta urinib ko'ring."


class BotApiError(WebError):
    """Bot qaytargan xato (uning o'zbekcha xabari saqlanadi)."""

    status = 400


class ValidationError(WebError):
    code = "VALIDATION"
    status = 422
    default_message = "Kiritilgan ma'lumot noto'g'ri."


class NotFoundError(WebError):
    code = "NOT_FOUND"
    status = 404
    default_message = "Topilmadi."


class RateLimitedError(WebError):
    code = "RATE_LIMITED"
    status = 429
    default_message = "So'rovlar juda ko'p. Birozdan keyin qayta urinib ko'ring."


class AgentUnavailableError(WebError):
    code = "AGENT_UNAVAILABLE"
    status = 503
    default_message = "AI agent o'chirilgan yoki sozlanmagan (Claude kaliti yo'q)."
