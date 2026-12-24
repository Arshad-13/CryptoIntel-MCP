"""Send short messages to wherever the user asked for them: a phone (ntfy, Telegram) or a chat webhook."""

import logging

from .config import Settings
from .errors import ProviderError
from .providers.http import Http

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, http: Http, settings: Settings):
        self.http, self.settings = http, settings

    def channels(self) -> dict[str, tuple[str, dict[str, str]]]:
        """Name -> address and fixed fields. Addresses contain secrets, so they are never logged or shown."""
        s = self.settings
        found: dict[str, tuple[str, dict[str, str]]] = {}
        if s.alert_webhook_url:
            found["webhook"] = (s.alert_webhook_url.get_secret_value(), {})
        if s.ntfy_topic:
            found["ntfy"] = (
                s.ntfy_server.rstrip("/"),
                {"topic": s.ntfy_topic.get_secret_value(), "title": "CryptoIntel"},
            )
        if s.telegram_bot_token and s.telegram_chat_id:
            url = f"https://api.telegram.org/bot{s.telegram_bot_token.get_secret_value()}/sendMessage"
            found["telegram"] = (url, {"chat_id": s.telegram_chat_id.get_secret_value()})
        return found

    async def send(self, message: str) -> dict[str, str | None]:
        """Send to every channel once. Returns each channel's error, or None where it worked."""
        results: dict[str, str | None] = {}
        for name, (url, fields) in self.channels().items():
            # Discord reads 'content' and Slack 'text'; ntfy reads 'message' and Telegram 'text'
            body = {"webhook": {"content": message, "text": message}, "ntfy": {"message": message}}.get(
                name, {"text": message}
            )
            try:
                await self.http.post_json(url, {**fields, **body})
                results[name] = None
            except ProviderError as exc:
                results[name] = str(exc)
                log.warning("Notification through %s failed: %s", name, exc)
        return results
