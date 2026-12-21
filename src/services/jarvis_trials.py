"""Owner-reviewed, time-limited changes to a fixed voice preset only."""
from services import jarvis_voice as voice, jarvis_ratings as ratings

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS jarvis_voice_trials (
        id bigserial PRIMARY KEY, chat_id bigint NOT NULL, created timestamptz NOT NULL DEFAULT now(),
        preset text NOT NULL DEFAULT 'compact-v1', evidence text NOT NULL, members int NOT NULL,
        status text NOT NULL DEFAULT 'pending' CHECK(status IN
            ('pending','active','rejected','reverted','expired','withdrawn')),
        decided timestamptz, owner_id bigint, ended timestamptz)""",
    "ALTER TABLE jarvis_voice_trials ADD COLUMN IF NOT EXISTS prompt_version integer",
    "ALTER TABLE jarvis_voice_trials ADD COLUMN IF NOT EXISTS rating_reason text",
    "ALTER TABLE jarvis_voice_trials ADD COLUMN IF NOT EXISTS rating_targets bigint[]",
    """CREATE UNIQUE INDEX IF NOT EXISTS jarvis_one_trial ON jarvis_voice_trials(chat_id)
        WHERE status IN ('pending','active')""",
)
# Joining later never replaces the contribution of somebody who left.
LATEST_VERSION = "(SELECT id FROM prompt_versions ORDER BY created_at DESC LIMIT 1)"
# Require the original evidence to remain valid. A replacement vote cannot
# silently reactivate an earlier approval after the evidence was withdrawn.
SUPPORT = """EXISTS (SELECT 1 FROM jarvis_reply_ratings r
    JOIN jarvis_style_samples s ON s.chat_id=r.chat_id AND s.message_id=r.source
    WHERE r.chat_id=t.chat_id AND r.target=ANY(t.rating_targets)
      AND r.reason=t.rating_reason AND r.changed<=t.created
      AND s.sent>now()-interval '30 days'
    HAVING count(DISTINCT r.target)>=2 AND count(DISTINCT r.user_id)>=2)"""
INTACT = f"""t.prompt_version IS NOT NULL AND t.prompt_version={LATEST_VERSION}
    AND t.members=(SELECT count(*) FROM jarvis_style_members s
    WHERE s.chat_id=t.chat_id AND s.since<=t.created)
    AND (t.preset='compact-v1' OR (t.preset='scene-v1' AND {SUPPORT}))"""
CURRENT = """coalesce(t.decided,t.created) > now()-interval '168 hours'"""
MEMBER = f"""SELECT coalesce((SELECT t.preset FROM jarvis_voice_trials t
    WHERE t.chat_id=m.chat_id AND t.status='active'
      AND {CURRENT} AND {INTACT}), '')
    FROM jarvis_style_members m WHERE m.chat_id=%s AND m.user_id=%s"""
CLOSE = f"""UPDATE jarvis_voice_trials t SET ended=now(),rating_targets=NULL,
    status=CASE WHEN NOT ({INTACT}) THEN 'withdrawn' ELSE 'expired' END
    WHERE t.chat_id=%s AND t.status IN ('pending','active') AND NOT ({CURRENT} AND {INTACT})"""
OFFER = f"""INSERT INTO jarvis_voice_trials(chat_id,evidence,prompt_version,members)
    SELECT %s,%s,%s,count(*) FROM jarvis_style_members WHERE chat_id=%s
    HAVING count(*)>=2 AND %s={LATEST_VERSION} AND NOT EXISTS (SELECT 1 FROM jarvis_voice_trials WHERE chat_id=%s AND prompt_version={LATEST_VERSION}
        AND coalesce(ended,decided,created)>now()-interval '168 hours')
    ON CONFLICT DO NOTHING"""
SCENE_OFFER = f"""WITH candidates AS (
    SELECT r.chat_id,e.version,r.reason,array_agg(DISTINCT r.target) AS targets
    FROM jarvis_reply_ratings r JOIN ({ratings.ELIGIBLE}) e USING(chat_id,target,source)
    WHERE e.version=%s AND e.version={LATEST_VERSION} AND r.reason IN ('personal','cringe')
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
          WHERE p.chat_id=r.chat_id AND p.user_id=r.user_id AND p.disabled)
      AND NOT EXISTS (SELECT 1 FROM jarvis_voice_trials old
          WHERE old.chat_id=r.chat_id AND old.prompt_version=e.version
          AND (old.status IN ('active','pending') OR coalesce(old.ended,old.decided,old.created)
             >=least(r.changed, now()-interval '168 hours')))
    GROUP BY r.chat_id,e.version,r.reason
    HAVING count(DISTINCT r.target)>=2 AND count(DISTINCT r.user_id)>=2
    ORDER BY count(DISTINCT r.target) DESC, r.reason DESC LIMIT 1)
    INSERT INTO jarvis_voice_trials(chat_id,preset,evidence,prompt_version,members,rating_reason,rating_targets)
    SELECT chat_id,'scene-v1',concat('V',version,' · Двое или больше выбрали «',
        CASE WHEN reason='personal' THEN 'Наезд' ELSE 'Кринж' END,
        '». Разных ответов — ',cardinality(targets),'. Ссылки в /humor review.'),
        version,(SELECT count(*) FROM jarvis_style_members s WHERE s.chat_id=c.chat_id),
        reason,targets FROM candidates c ON CONFLICT DO NOTHING"""
LATEST = """SELECT id,status,evidence,created,decided,ended,preset FROM jarvis_voice_trials
    WHERE chat_id=%s AND preset IN ('compact-v1','scene-v1') ORDER BY id DESC LIMIT 1"""
DECIDE = f"""UPDATE jarvis_voice_trials t SET status=%s,owner_id=%s,decided=now(),
    rating_targets=CASE WHEN %s THEN rating_targets END
    WHERE chat_id=%s AND id=%s AND (preset='compact-v1' OR (preset='scene-v1' AND %s)) AND status='pending'
    AND {CURRENT} AND {INTACT} RETURNING id"""
REVERT = """UPDATE jarvis_voice_trials SET status='reverted',ended=now(),rating_targets=NULL
    WHERE chat_id=%s AND id=%s AND owner_id=%s AND status='active' AND preset IN ('compact-v1','scene-v1')
    RETURNING id"""


def available(chat):
    return voice.mode(chat) == "inject" and bool(voice.approved()) and not voice.compact_enabled()


async def refresh(sql, chat, review, *, rated=False):
    await sql(CLOSE, (chat,))
    if not available(chat) or review.prompt_version is None:
        return
    if rated and ratings.active(chat):
        await sql(SCENE_OFFER, (chat, review.prompt_version))
    if not review.propose:
        await sql("""UPDATE jarvis_voice_trials SET status='withdrawn',ended=now()
                     WHERE chat_id=%s AND status='pending' AND preset='compact-v1'""", (chat,))
        return
    reason = (f"V{review.prompt_version} · Медиана участников — {review.typical:g} слов. Длиннее семи слов — "
              f"{review.long} из {review.changed} ответов. Участников — {review.authors}, дней — {review.days}.")
    await sql(OFFER, (chat, reason, review.prompt_version, chat, review.prompt_version, chat))


async def decide(sql, chat, uid, data):
    from config.settings import Settings
    if uid != Settings.MAX_ID or uid not in Settings.ADMIN_IDS:
        return False
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "jtrial" or not parts[1].isascii() or not parts[1].isdigit() or len(parts[1]) > 18:
        return False
    number, action = int(parts[1]), parts[2]
    if action == "undo":
        return bool(await sql(REVERT, (chat, number, uid)))
    if action not in ("yes", "no") or not available(chat):
        return False
    status = "active" if action == "yes" else "rejected"
    return bool(await sql(DECIDE, (status, uid, action == "yes", chat, number, ratings.active(chat) or action == "no")))


def card(row):
    from datetime import timedelta
    from services.jarvis_life import KYIV
    number, status, reason, created, decided, ended, preset = row
    prefix = f"jtrial:{number}:"
    change = ("Шутить про предмет или обстоятельства. Не оценивать друзей и не приплетать их старые промахи."
              if preset == "scene-v1" else "В подходящих шутках просить до семи слов, без эмодзи и точки.")
    lines = [f"Опыт №{number} · {preset} · {created.astimezone(KYIV):%d.%m.%Y}", reason,
             change + " Основной промпт не меняется."]
    buttons = []
    if status in ("pending", "active"):
        until = ((decided or created) + timedelta(hours=168)).astimezone(KYIV)
        if status == "pending":
            lines.append(f"Решение до {until:%d.%m %H:%M} по Киеву. Через 7 дней после запуска верну обычный стиль.")
            buttons = [("Проба на 7 дней", prefix+"yes"), ("Отклонить", prefix+"no")]
        else:
            lines.append(f"Проба идёт до {until:%d.%m %H:%M} по Киеву. Затем верну обычный стиль.")
            buttons = [("Вернуть обычный стиль", prefix+"undo")]
    else:
        label = {"withdrawn": "Основание изменилось", "rejected": "Отклонено",
                 "expired": "Срок истёк", "reverted": "Отменено владельцем"}[status]
        lines.append(f"{label} · {(ended or decided).astimezone(KYIV):%d.%m %H:%M} по Киеву.")
    return "\n".join(lines), buttons


# Only real, delivered persona replies with an explicit cue marker. Limit the
# baseline to the same elapsed time as the trial. A missing marker is unknown.
PERIODS = """WITH bounds AS (
    SELECT chat_id,prompt_version,preset,decided AS start_at,
           least(now(),ended,decided+interval '168 hours') AS end_at
    FROM jarvis_voice_trials WHERE chat_id=%s AND id=%s AND decided IS NOT NULL),
marked AS (
    SELECT t.reply_message_id AS mid,CASE WHEN t.data->>'voice_variant'='base' THEN 'base' ELSE 'trial' END AS variant
    FROM bounds b JOIN llm_traces t ON t.chat_id=b.chat_id AND t.prompt_version=b.prompt_version
    JOIN messages m ON m.chat_id=t.chat_id AND m.message_id=t.reply_message_id
    JOIN jarvis_style_samples s ON s.chat_id=m.chat_id AND s.message_id=m.reply_to_message_id
    WHERE t.kind='persona' AND m.user_id=0 AND m.name='Jarvis'
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
        WHERE p.chat_id=s.chat_id AND p.user_id=s.user_id AND p.disabled)
      AND ((t.created_at>=b.start_at-(b.end_at-b.start_at) AND t.created_at<b.start_at
            AND t.data->>'voice_variant'='base')
        OR (t.created_at>=b.start_at AND t.created_at<b.end_at
            AND t.data->>'voice_variant'=b.preset)))
SELECT mid,min(variant) FROM marked GROUP BY mid HAVING count(distinct variant)=1"""


async def comparison(sql, chat, number):
    from collections import defaultdict
    from services.jarvis_growth import FEEDBACK
    from services.jarvis_humor import vote_result
    variants = dict(await sql(PERIODS, (chat, number)))
    if not variants:
        return "Пока нет доставленных ответов с отметкой варианта."
    votes = defaultdict(lambda: defaultdict(set))
    costs = {}
    for mid, cost, actor, signal in await sql(FEEDBACK, (chat, list(variants))):
        costs[mid] = cost
        if actor is not None:
            votes[mid][actor].add(signal)
    lines = ["Равные периоды до и во время пробы · только ответы с отметкой варианта"]
    for variant, name in (("base", "До"), ("trial", "Проба")):
        ids = {mid for mid, value in variants.items() if value == variant}
        rated = [vote_result(votes[mid]) for mid in ids if mid in votes]
        prices = [costs[mid] for mid in ids if costs.get(mid) is not None]
        price = f"${sum(prices):.5f} за {len(prices)}/{len(ids)}" if prices else "нет цены"
        lines.append(f"{name} · ответов {len(ids)}, оценили {len(rated)}, поддержали двое или больше "
                     f"{sum(win for _, win in rated)}, негатив {sum(bad for bad, _ in rated)}, {price}.")
    return "\n".join(lines)
