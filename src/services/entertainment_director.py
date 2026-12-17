"""Coordinate short game starts with the existing Telegram schedules."""
import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)


class EntertainmentDirector:
    def __init__(self, chat, sql, claim, next_posts, court, boss):
        self.chat = chat
        self.sql = sql
        self.claim = claim
        self.next_posts = next_posts
        self.court = court
        self.boss = boss

    async def allow(self, chat, *, scheduled=False, reserve=True):
        if chat != self.chat:
            return True
        try:
            if not scheduled:
                now = datetime.now(timezone.utc)
                if any(-5 <= (at - now).total_seconds() <= 65 for at in self.next_posts() if at):
                    return False
            if await self.court.get_active_game(chat):
                return False
            lobby = await self.boss.get_open_lobby()
            if lobby and lobby["chat_id"] == chat:
                return False
            if reserve:
                return bool(await self.sql(self.claim, (chat, "who", 60)))
            return not await self.sql(
                "SELECT 1 FROM jarvis_intervals WHERE chat_id=%s AND kind='who' AND until_at>now()",
                (chat,))
        except Exception:
            log.warning("Could not check game availability", exc_info=True)
            return False
