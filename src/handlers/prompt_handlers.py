"""Telegram commands for editing the AI Identity prompt.

All commands require the sender to be in prompt_admins. Non-admins are
silently ignored to avoid spam from random chat members.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, BufferedInputFile

from services.command_menu import refresh_private_menu
from services.prompt_service import get_prompt_service

logger = logging.getLogger(__name__)
prompt_router = Router(name="prompt")

_LOCAL_TZ = ZoneInfo("Europe/Copenhagen")
_MIN_LEN = 20
_MAX_LEN = 8000
_TG_TEXT_LIMIT = 4000
_ATTACHMENT_MAX = 16 * 1024  # 16 KB

# Self-improve loop approval: jarvis_loop.sh drops the proposed persona line here and the
# digest promises «ответь „ок" — применю». The handler below fulfils that promise.
_PENDING_FIX_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "data", "loop_pending_fix.txt")
)
_PENDING_FIX_TTL = 7 * 86400  # an old «ок» must not apply a forgotten fix
_OK_RE = re.compile(r"^\s*(ок|окей|ok)((?:[\s,]+\d+)*)\s*[.!)]*\s*$", re.IGNORECASE)


def parse_fix_queue(text: str) -> list[dict]:
    """jarvis_loop.sh writes proposals as blocks split by a `---` line, each starting with
    `# YYYY-MM-DD`. A block is either lines to append or a `REPLACE:` / `WITH:` pair."""
    items = []
    for block in re.split(r"^---\s*$", text, flags=re.M):
        lines = block.strip().splitlines()
        if not lines:
            continue
        day = lines[0][1:].strip() if lines[0].startswith("#") else ""
        body = "\n".join(lines[1:] if day else lines).strip()
        if body:
            items.append({"date": day, "body": body})
    return items


def format_fix_queue(items: list[dict]) -> str:
    return "\n---\n".join(f"# {i['date']}\n{i['body']}" for i in items) + ("\n" if items else "")


def apply_fix(persona: str, body: str) -> tuple[str, str | None]:
    """(new persona, error). REPLACE needs the exact existing line; anything else is appended."""
    m = re.match(r"^REPLACE:\s*(.+?)\s*\nWITH:\s*(.*)$", body.strip(), flags=re.S)
    if not m:
        return f"{persona.rstrip()}\n{body.strip()}", None
    old, new = m.group(1).strip(), m.group(2).strip()
    if persona.count(old) != 1:
        return persona, "строки для замены нет в текущей персоне (или она не одна)"
    return persona.replace(old, new), None


def _fmt_ts(dt: datetime | None) -> str:
    if not dt:
        return "?"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_LOCAL_TZ).strftime("%d.%m %H:%M")


async def _require_admin(message: Message) -> bool:
    """Return True if sender is admin; otherwise log+ignore and return False."""
    ps = get_prompt_service()
    uid = message.from_user.id if message.from_user else 0
    if await ps.is_admin(uid):
        return True
    logger.info(f"prompt_handlers: ignored {message.text!r} from non-admin {uid}")
    return False


async def _send_long(message: Message, text: str, filename: str = "prompt.txt") -> None:
    """Send text inline if short, otherwise as a .txt document."""
    if len(text) <= _TG_TEXT_LIMIT:
        await message.reply(text)
    else:
        await message.reply_document(
            BufferedInputFile(text.encode("utf-8"), filename=filename),
            caption=f"({len(text)} chars)",
        )


async def _resolve_user_id(arg: str) -> tuple[int | None, str | None]:
    """Parse '@username' or numeric id from arg. Returns (user_id, username) or (None, None).

    For @username, looks up in `messages` table (populated by /sho_tam_novogo's
    auto-store). If not seen, returns (None, None) — caller asks for numeric id.
    """
    arg = arg.strip()
    if arg.startswith("@"):
        username = arg[1:]
        ps = get_prompt_service()
        async with ps.db.connection() as conn:
            cur = await conn.execute(
                "SELECT user_id FROM messages WHERE chat_id = %s AND name = %s "
                "ORDER BY timestamp DESC LIMIT 1",
                (Settings.CHAT_IDS['main'], username),
            )
            row = await cur.fetchone()
            if row:
                return int(row[0]), username
            return None, None
    try:
        return int(arg), None
    except ValueError:
        return None, None


@prompt_router.message(
    F.chat.type == "private",
    F.text.regexp(_OK_RE),
    F.func(lambda m: os.path.exists(_PENDING_FIX_PATH)),
)
async def loop_fix_approve(message: Message):
    """Apply the self-improve loop's queued persona fixes on Max's «ок» (all) or «ок 2 3» (those) in a DM."""
    if not await _require_admin(message):
        return
    try:
        stale = time.time() - os.path.getmtime(_PENDING_FIX_PATH) > _PENDING_FIX_TTL
        with open(_PENDING_FIX_PATH, encoding="utf-8") as f:
            queue = parse_fix_queue(f.read())
    except OSError as e:
        logger.error(f"loop_fix_approve: cannot read pending fix: {e}")
        await message.reply("Не смог прочитать предложенный фикс — применяй вручную")
        return
    if stale or not queue:
        os.remove(_PENDING_FIX_PATH)
        await message.reply("Предложения петли устарели или пустые — сброшено, жди следующий цикл")
        return

    picked = [int(n) for n in re.findall(r"\d+", _OK_RE.match(message.text).group(2) or "")]
    wanted = picked or list(range(1, len(queue) + 1))
    if any(n < 1 or n > len(queue) for n in wanted):
        await message.reply(f"В очереди {len(queue)} предложений — номера от 1 до {len(queue)}")
        return

    ps = get_prompt_service()
    persona = await ps.get_current_identity()
    applied, failed = [], []
    for n in wanted:
        persona, err = apply_fix(persona, queue[n - 1]["body"])
        (failed if err else applied).append((n, err))
    if applied:
        author = message.from_user
        try:
            new_id = await ps.set_identity(
                persona,
                author_id=author.id if author else 0,
                author_name="loop",
                note=f"loop fixes {', '.join(str(n) for n, _ in applied)} approved via «ок»",
            )
        except Exception as e:
            logger.error(f"loop_fix_approve: DB error: {e}")
            await message.reply("Ошибка БД, фиксы НЕ применены — повтори «ок» позже или применяй вручную")
            return
    done = {n for n, _ in applied} | {n for n, _ in failed}
    rest = [item for i, item in enumerate(queue, 1) if i not in done]
    if rest:
        with open(_PENDING_FIX_PATH, "w", encoding="utf-8") as f:
            f.write(format_fix_queue(rest))
    else:
        os.remove(_PENDING_FIX_PATH)
    lines = [f"Применил {', '.join(f'№{n}' for n, _ in applied)} → identity v{new_id}" if applied else "Ничего не применил"]
    lines += [f"№{n} пропущен: {err}" for n, err in failed]
    if rest:
        lines.append(f"В очереди осталось {len(rest)}")
    await message.reply("\n".join(lines))


@prompt_router.message(Command("prompt"))
async def cmd_prompt(message: Message):
    if not await _require_admin(message):
        return
    service = get_prompt_service()
    text = await service.get_current_identity()
    vid = getattr(service, "_cache_version_id", None)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    header = f"Активная версия: v{vid if vid is not None else '? (seed-файл)'} · sha256 {digest} · {len(text)} символов"
    if vid is not None:
        v = await service.get_version(vid)
        if v and v.get("note"):
            header += f"\n[{v['note']}]"
    await _send_long(message, f"{header}\n\n{text}", filename=f"identity-v{vid}.md")


@prompt_router.message(Command("setprompt"))
async def cmd_setprompt(message: Message, command: CommandObject):
    if not await _require_admin(message):
        return
    content: str | None = (command.args or "").strip() or None

    # Attachment fallback: .txt or .md document
    if not content and message.document:
        doc = message.document
        name = (doc.file_name or "").lower()
        if not (name.endswith(".txt") or name.endswith(".md")):
            await message.reply("Поддерживаются только .txt / .md файлы")
            return
        if (doc.file_size or 0) > _ATTACHMENT_MAX:
            await message.reply(f"Файл слишком большой (макс {_ATTACHMENT_MAX} байт)")
            return
        file = await message.bot.download(doc)
        content = file.read().decode("utf-8").strip()

    if not content:
        await message.reply(
            "Использование: /setprompt <текст>\n"
            "Или приложи .txt/.md файл с командой /setprompt"
        )
        return
    if len(content) < _MIN_LEN:
        await message.reply(f"Слишком коротко, минимум {_MIN_LEN} символов")
        return
    if len(content) > _MAX_LEN:
        await message.reply(f"Слишком длинно, максимум {_MAX_LEN} символов")
        return

    author = message.from_user
    author_name = (author.username or author.full_name) if author else None
    try:
        new_id = await get_prompt_service().set_identity(
            content, author_id=author.id if author else 0, author_name=author_name
        )
    except Exception as e:
        logger.error(f"setprompt: DB error: {e}")
        await message.reply("Ошибка БД, попробуй позже")
        return
    await message.reply(f"OK, Identity v{new_id} установлен ({len(content)} символов)")


@prompt_router.message(Command("promptlog"))
async def cmd_promptlog(message: Message):
    if not await _require_admin(message):
        return
    versions = await get_prompt_service().list_versions(limit=7)
    if not versions:
        await message.reply("История пуста")
        return
    lines = []
    for v in versions:
        note = f" [{v['note']}]" if v.get("note") else ""
        lines.append(
            f"v{v['id']} — {v.get('author_name') or v['author_id']}, "
            f"{_fmt_ts(v['created_at'])}, {v['length']} симв{note}\n"
            f"  «{v['preview']}…»"
        )
    await message.reply("\n\n".join(lines))


@prompt_router.message(Command("promptshow"))
async def cmd_promptshow(message: Message, command: CommandObject):
    if not await _require_admin(message):
        return
    args = (command.args or "").strip()
    try:
        vid = int(args)
    except ValueError:
        await message.reply("Использование: /promptshow <номер версии>")
        return
    v = await get_prompt_service().get_version(vid)
    if not v:
        await message.reply(f"Версии v{vid} не существует")
        return
    header = (
        f"v{v['id']} — {v.get('author_name') or v['author_id']}, "
        f"{_fmt_ts(v['created_at'])}"
    )
    if v.get("note"):
        header += f" [{v['note']}]"
    await _send_long(message, f"{header}\n\n{v['content']}", filename=f"identity-v{vid}.md")


@prompt_router.message(Command("rollback"))
async def cmd_rollback(message: Message, command: CommandObject):
    if not await _require_admin(message):
        return
    args = (command.args or "").strip()
    if args:
        try:
            target = int(args)
        except ValueError:
            await message.reply("Использование: /rollback [номер версии]")
            return
    else:
        versions = await get_prompt_service().list_versions(limit=2)
        if len(versions) < 2:
            await message.reply("Нет предыдущей версии для отката")
            return
        target = versions[1]["id"]

    author = message.from_user
    author_name = (author.username or author.full_name) if author else None
    new_id = await get_prompt_service().rollback_to(
        target, author_id=author.id if author else 0, author_name=author_name
    )
    if new_id is None:
        await message.reply(f"Версии v{target} не существует")
        return
    await message.reply(f"OK, откатились на v{target}, новая запись v{new_id}")


@prompt_router.message(Command("grant"))
async def cmd_grant(message: Message, command: CommandObject):
    if not await _require_admin(message):
        return
    args = (command.args or "").strip()
    if not args:
        await message.reply("Использование: /grant <user_id или @username>")
        return
    target_id, username = await _resolve_user_id(args)
    if target_id is None:
        await message.reply(
            f"Не могу найти {args} — попроси его написать в чат, "
            "или дай числовой user_id"
        )
        return
    granter = message.from_user.id if message.from_user else 0
    added = await get_prompt_service().grant(target_id, username, granter)
    await refresh_private_menu(message.bot, target_id, True)
    if added:
        logger.info(f"prompt_handlers: granted {target_id} by {granter}")
        await message.reply(f"OK, {args} (id={target_id}) добавлен в админы")
    else:
        await message.reply(f"{args} уже админ")


@prompt_router.message(Command("revoke"))
async def cmd_revoke(message: Message, command: CommandObject):
    if not await _require_admin(message):
        return
    args = (command.args or "").strip()
    if not args:
        await message.reply("Использование: /revoke <user_id или @username>")
        return
    target_id, _ = await _resolve_user_id(args)
    if target_id is None:
        await message.reply(f"Не могу найти {args}")
        return
    ok, msg = await get_prompt_service().revoke(target_id)
    if ok:
        await refresh_private_menu(message.bot, target_id, False)
    await message.reply(f"{args}: {msg}")


@prompt_router.message(Command("admins"))
async def cmd_admins(message: Message):
    if not await _require_admin(message):
        return
    admins = await get_prompt_service().list_admins()
    if not admins:
        await message.reply("Админов нет")
        return
    lines = []
    for a in admins:
        granted = f"by {a['granted_by']}" if a["granted_by"] else "bootstrap"
        uname = f"@{a['username']}" if a.get("username") else ""
        lines.append(f"{a['user_id']} {uname} — {granted}, {_fmt_ts(a['granted_at'])}")
    await message.reply("\n".join(lines))
