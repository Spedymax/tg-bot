"""Private admin inspection and self-service controls for the selected group."""
import logging
from aiogram import Router
from aiogram.filters import Command

from config.settings import Settings
from services import jarvis_personality as social
from services.memory_v2 import MEMBERS

log = logging.getLogger(__name__)


class PersonalityHandlers:
    def __init__(self, service):
        self.service = service
        self.router = Router()
        self.router.message.register(self.report, Command("jarvis_state"))
        self.router.message.register(self.personal, Command("jarvis_me"))

    async def report(self, message):
        if (message.chat.type != "private" or not message.from_user
                or message.from_user.id not in Settings.ADMIN_IDS):
            return
        chat = social.group()
        if not social.active(chat):
            return await message.answer("Характер выключен или группа не настроена.")
        try:
            lines = [f"Джарвис · {social.mode()} · последние 30 дней"]
            general = None
            for uid, (name, _) in MEMBERS.items():
                state = await self.service.state(chat, uid)
                if state is None or not state.count:
                    continue
                general = state
                lines.append(f"{name} — {state.tone} · {state.count} эп. · {state.reason}")
            general = general or await self.service.state(chat, message.from_user.id)
            if general:
                lines.insert(1, f"Настроение — {general.mood}. Увлечение — {general.interest}.")
                lines.append(f"Общих моментов за неделю — {len(general.moments)}.")
            if social.mode() == "shadow":
                lines.append("Пока только наблюдаю. Ответы без изменений.")
            await message.answer("\n".join(lines))
        except Exception:
            log.exception("Personality report failed")
            await message.answer("Состояние временно недоступно.")

    async def personal(self, message):
        actor = message.from_user
        if not actor or actor.is_bot or message.sender_chat:
            return
        chat = social.group()
        if not chat or (message.chat.type != "private" and message.chat.id != chat):
            return
        action = (message.text.split(maxsplit=1) + [""])[1].strip().lower()
        if action and action not in ("on", "off", "reset"):
            return await message.answer("/jarvis_me · /jarvis_me off · /jarvis_me reset · /jarvis_me on")
        try:
            if not social.active(chat):
                exists = await self.service.db.execute_query_strict(
                    "SELECT 1 WHERE to_regclass('jarvis_social_prefs') IS NOT NULL")
                if not exists or action not in ("off", "reset"):
                    return await message.answer("Персонализация сейчас выключена.")
            if action:
                await self.service.preference(chat, actor.id, action)
                return await message.answer({
                    "off": "Сигналы удалены. Персонализация отключена.",
                    "on": "Персонализация включена. Учитываю новые события.",
                    "reset": "Начинаем с чистого листа. Настройку участия сохранил.",
                }[action])
            if message.chat.type != "private":
                return await message.answer("Посмотреть свой профиль можно через /jarvis_me в личке.")
            state = await self.service.state(chat, actor.id)
            body = (f"Тон в группе — {state.tone}. Событий за 30 дней — {state.count}. "
                    f"Сигнал — {state.reason}." if state else "Ты отключил персонализацию.")
            if state and state.reason_target and str(chat).startswith("-100") and len(str(chat)) > 4:
                # The bot's original group message, only for the reacting person.
                body += f' <a href="https://t.me/c/{str(chat)[4:]}/{state.reason_target}">Реплика Джарвиса</a>'
            if social.mode() == "shadow":
                body += "\nПробный режим. На ответы пока не влияет."
            await message.answer(body + "\n/jarvis_me off — отключить и стереть сигналы"
                                 "\n/jarvis_me reset — начать с чистого листа"
                                 "\n/jarvis_me on — включить"
                                 "\nПамять чата и общий журнал реакций управляются отдельно.")
        except Exception:
            log.exception("Personalization preference failed")
            await message.answer("Не удалось проверить настройки. Попробуй позже.")
