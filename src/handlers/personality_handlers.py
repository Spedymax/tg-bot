"""Private admin inspection and self-service controls for the selected group."""
import asyncio
import logging
from aiogram import F, Router
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from services import jarvis_ballot
from aiogram.filters import Command

from config.settings import Settings
from services import jarvis_personality as social, jarvis_style, jarvis_callbacks, jarvis_voice
from services.memory_v2 import MEMBERS

log = logging.getLogger(__name__)


class PersonalityHandlers:
    def __init__(self, service):
        self.service = service
        self.router = Router()
        self.router.message.register(self.report, Command("jarvis_state"))
        self.router.message.register(self.personal, Command("jarvis_me"))

        self.router.callback_query.register(self.vote_style, F.data.startswith("jstyle:"))

    @staticmethod
    def ballot(row):
        text, prefix = jarvis_ballot.card(row)
        buttons = None
        if prefix:
            buttons = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=label, callback_data=f"{prefix}:{key}")
                for key, label in (("1", "Первый"), ("2", "Второй"), ("0", "Оба мимо"))]])
        return dict(text=text, reply_markup=buttons)

    async def vote_style(self, call):
        chat = social.group()
        uid = call.from_user.id
        if (not call.message or call.message.chat.type != "private" or call.message.chat.id != uid
                or call.from_user.is_bot or not jarvis_style.active(chat)):
            return await call.answer("Голосование недоступно.")
        rows = await jarvis_ballot.cast(self.service.db.execute_query_strict, chat, uid, call.data)
        if not rows:
            return await call.answer("Открой /jarvis_me style test заново.")
        await call.answer()
        await call.message.edit_text(**self.ballot(rows[0]))

    async def style(self, message, action):
        actor = message.from_user
        chat = social.group()
        private = message.chat.type == "private"
        if (not actor or actor.is_bot or message.sender_chat or not chat
                or (not private and message.chat.id != chat)):
            return
        sql = self.service.db.execute_query_strict
        key = (chat, actor.id)
        try:
            if action == "off":
                if await sql("SELECT 1 WHERE to_regclass('jarvis_style_members') IS NOT NULL"):
                    await sql(jarvis_style.LEAVE, key)
                return await message.answer("Участие отключено. Мои ссылки на твои реплики удалены.")
            if not jarvis_style.active(chat):
                return await message.answer("Наблюдение за стилем выключено.")
            if action == "on":
                if message.forward_origin or message.via_bot:
                    return await message.answer("Для участия напиши /jarvis_me style on самостоятельно.")
                await sql(jarvis_style.JOIN, key + key)
            if action == "test":
                if not private or message.chat.id != actor.id:
                    return await message.answer("Открой /jarvis_me style test в личке с ботом.")
                rows = await jarvis_ballot.open_card(sql, chat, actor.id)
                if not rows:
                    return await message.answer("Для участия сначала включи /jarvis_me style on.")
                return await message.answer(**self.ballot(rows[0]), protect_content=True)
            membership = await sql(jarvis_style.MEMBER, key)
            joined = bool(membership)
            effect = ("В ответах участникам могу пробовать новые приёмы юмора."
                      if jarvis_voice.mode(chat) == "inject" and jarvis_voice.approved()
                      else "Ответы не меняю.")
            lines = ["Твоё участие — " + ("включено" if joined else "выключено"),
                     "Учитываю новые реплики основной группы до 30 дней. "
                     "Общие выражения видны администратору в личке. " + effect,
                     "/jarvis_me style on — участвовать · /jarvis_me style off — удалить вклад"]
            if joined and membership[0][0]:
                lines.append("Участие включил администратор группы.")
            if joined and private:
                lines.append("/jarvis_me style test — выбрать лучшие ответы в шести сценах.")
            if action == "on" and not joined:
                lines.append("Сначала включи персонализацию через /jarvis_me on.")
            if private and actor.id in Settings.ADMIN_IDS and not action:
                rows = await sql(jarvis_style.READ, (chat,))
                lines.append(jarvis_style.report(await asyncio.to_thread(jarvis_style.analyze, rows)))
                lines.append(jarvis_callbacks.report(await asyncio.to_thread(jarvis_callbacks.find, rows)))
            await message.answer("\n".join(lines))
        except Exception:
            log.warning("Style controls unavailable")
            await message.answer("Настройки стиля временно недоступны. Попробуй ещё раз.")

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
            if social.opinions_active(chat):
                from services import jarvis_opinions
                try:
                    views = await jarvis_opinions.read(self.service.db.execute_query_strict, chat)
                    lines.append("\nИгровые мнения за всё время")
                    for key, trail in views.items():
                        lines.append(f"{jarvis_opinions.TITLES[key]} · {trail[-1].line()}")
                    lines.append("История в группе — /opinions history")
                except Exception:
                    log.warning("Game opinions unavailable", exc_info=True)
                    lines.append("Игровой журнал временно недоступен.")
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
        if action.split()[:1] == ["style"]:
            return await self.style(message, action[5:].strip())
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
                    "reset": "Сигналы удалены. Участие в словаре сброшено. Настройку персонализации сохранил.",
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
            if jarvis_style.active(chat):
                body += "\n/jarvis_me style — участие в словаре чата"
            await message.answer(body + "\n/jarvis_me off — отключить и стереть сигналы"
                                 "\n/jarvis_me reset — начать с чистого листа"
                                 "\n/jarvis_me on — включить"
                                 "\nПамять чата и общий журнал реакций управляются отдельно.")
        except Exception:
            log.exception("Personalization preference failed")
            await message.answer("Не удалось проверить настройки. Попробуй позже.")
