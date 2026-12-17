from flask import Flask, render_template, request, jsonify, send_from_directory
import os
import sys
import json
import logging
import re
import hmac
import hashlib
import time
import urllib.parse
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
import asyncio
import threading

import requests

parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src_dir = os.path.join(parent_dir, 'src')
sys.path.insert(0, parent_dir)
sys.path.insert(0, src_dir)

from services import slot_account

try:
    from config.settings import Settings
    from database.db_manager import DatabaseManager
    from database.player_service import PlayerService
    from services.wordle_logic import (
        score_guess, is_valid_guess, build_message_text, build_share_text,
        word_for_date, WORD_LENGTH, MAX_ATTEMPTS,
    )
    from services.boss_service import get_boss_service, DAMAGE as BOSS_DAMAGE
    from services.dungeon_service import get_dungeon_service
    from services.wordle_service import record_guess
except ImportError as e:
    Settings = DatabaseManager = PlayerService = None
    get_boss_service = get_dungeon_service = None
    BOSS_DAMAGE = {}
    score_guess = is_valid_guess = build_message_text = build_share_text = word_for_date = None
    WORD_LENGTH, MAX_ATTEMPTS = 5, 6

app = Flask(__name__)

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

if DatabaseManager and PlayerService:
    try:
        db_manager = DatabaseManager()
        from redis.asyncio import Redis
        player_service = PlayerService(db_manager, redis=Redis.from_url(Settings.REDIS_URL))
        logger.info("Database integration enabled")
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
        db_manager = None
        player_service = None
else:
    db_manager = None
    player_service = None

# --- async→sync bridge for the async DB layer (psycopg AsyncConnectionPool) ---
# The DB layer (PlayerService/DatabaseManager) is fully async, but Flask is sync.
# Run all DB coroutines on a single background event loop where the pool is opened.
_db_loop = asyncio.new_event_loop()
threading.Thread(target=_db_loop.run_forever, daemon=True, name="db-loop").start()


def run_async(coro):
    """Run a coroutine on the background DB loop and block for its result."""
    return asyncio.run_coroutine_threadsafe(coro, _db_loop).result()


if db_manager and player_service:
    try:
        run_async(db_manager.init_pool())
        logger.info("Async DB connection pool opened")
        if get_boss_service:
            get_boss_service(db_manager)  # boss event hooks (Pudginio) share this pool
        if get_dungeon_service:
            with open(os.path.join(parent_dir, 'assets', 'data', 'dungeon_content.json'), encoding='utf-8') as _f:
                get_dungeon_service(db_manager, json.load(_f))
    except Exception as e:
        logger.error(f"Failed to open DB pool, falling back to in-memory: {e}")
        db_manager = None
        player_service = None


async def _ensure_wordle_tables():
    await db_manager.execute_query(
        "CREATE TABLE IF NOT EXISTS wordle_daily ("
        "id SERIAL PRIMARY KEY, "
        "date DATE UNIQUE NOT NULL, "
        "word TEXT NOT NULL, "
        "chat_id BIGINT NOT NULL, "
        "message_id BIGINT, "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        (),
    )
    await db_manager.execute_query(
        "CREATE TABLE IF NOT EXISTS wordle_games ("
        "id SERIAL PRIMARY KEY, "
        "date DATE NOT NULL, "
        "player_id BIGINT NOT NULL, "
        "player_name TEXT, "
        "attempts INTEGER DEFAULT 0, "
        "guesses JSONB DEFAULT '[]', "
        "won BOOLEAN DEFAULT FALSE, "
        "finished BOOLEAN DEFAULT FALSE, "
        "finished_at TIMESTAMP, "
        "UNIQUE(date, player_id))",
        (),
    )


if db_manager and player_service:
    try:
        run_async(_ensure_wordle_tables())
        logger.info("Wordle tables ensured")
    except Exception as e:
        logger.error(f"Failed to ensure wordle tables: {e}")



@app.route('/miniapp')
@app.route('/miniapp/')
def index():
    return send_from_directory('.', 'slot_casino.html')

@app.route('/miniapp/slots')
def slots():
    return send_from_directory('.', 'slot_casino.html')

@app.route('/miniapp/casino')
def casino():
    return slots()


@app.route('/miniapp/api/slots/me', methods=['POST'])
@app.route('/miniapp/api/spin', methods=['POST'])
def slot_request():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(success=False, error="Неверный запрос"), 400
    user = _validate_init_data(data.get("init_data"))
    if not user or user.get("is_bot"):
        return jsonify(success=False, error="Открой казино через /casino_app в Telegram"), 401
    if not db_manager or not player_service:
        return jsonify(success=False, error="Казино временно недоступно"), 503
    uid = user["id"]
    if request.path.endswith("/me"):
        rows = run_async(db_manager.execute_query_strict(slot_account.READ, (uid,)))
        if not rows:
            return jsonify(success=False, error="Сначала зарегистрируйся через /start"), 404
        return jsonify(success=True, data=slot_account.status(rows[0]))
    try:
        day = date.fromisoformat(data["day"])
    except (ValueError, KeyError, TypeError):
        return jsonify(success=False, error="Обнови страницу"), 400
    used = data.get("used")
    if type(used) is not int or not 0 <= used < slot_account.LIMIT:
        return jsonify(success=False, error="Проверь лимит вращений"), 400
    result = run_async(slot_account.play(db_manager, player_service, uid, day, used))
    if result is None:
        return jsonify(success=False, error="Счётчик изменился. Обновляю баланс."), 409
    return jsonify(success=True, data=result)


# ── Wordle ───────────────────────────────────────────────────────────────────

def _today_kyiv():
    return datetime.now(ZoneInfo("Europe/Kyiv")).date()


def _current_puzzle():
    """Date and word of the active puzzle = the most recently POSTED daily
    (wordle_daily), not the raw calendar date. Between midnight and the ~11:00
    Kyiv group post the pinned message everyone opens is still yesterday's, so
    serving word_for_date(today) in that window makes players silently burn the
    new day's attempt on a puzzle nobody has posted yet — and their result is
    dropped by _refresh_wordle_message because the wordle_daily row for the new
    date doesn't exist. Using the stored word also survives answer-list edits
    shifting word_for_date indices. Falls back to the calendar date only before
    the first daily has ever been posted."""
    row = run_async(db_manager.execute_query(
        "SELECT date, word FROM wordle_daily ORDER BY date DESC LIMIT 1", ()
    ))
    if row:
        return row[0][0], row[0][1]
    today = _today_kyiv()
    return today, word_for_date(today)


def _validate_init_data(init_data: str, max_age_seconds: int = 86400):
    """Validate Telegram WebApp initData per the documented HMAC scheme, so a
    guess/result can never be attributed to the wrong Telegram user. Returns the
    parsed `user` dict on success, None otherwise."""
    if not isinstance(init_data, str) or not init_data or not Settings or not Settings.TELEGRAM_BOT_TOKEN:
        return None
    try:
        parsed = dict(urllib.parse.parse_qsl(init_data, strict_parsing=True))
    except Exception:
        return None
    received_hash = parsed.pop('hash', None)
    if not received_hash or not re.fullmatch('[a-f0-9]{64}', received_hash):
        return None
    data_check_string = '\n'.join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", Settings.TELEGRAM_BOT_TOKEN.encode(), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
        return None
    try:
        auth_date = int(parsed.get('auth_date', '0'))
    except ValueError:
        return None
    if not -60 <= time.time() - auth_date <= max_age_seconds:
        return None
    user_raw = parsed.get('user')
    if not user_raw:
        return None
    try:
        user = json.loads(user_raw)
    except Exception:
        return None
    if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0:
        return None
    return user


def _get_or_create_game(today, player_id, player_name):
    row = run_async(db_manager.execute_query_strict(
        "SELECT attempts, guesses, won, finished FROM wordle_games WHERE date=%s AND player_id=%s",
        (today, player_id),
    ))
    if row:
        attempts, guesses, won, finished = row[0]
        return {'attempts': attempts, 'guesses': guesses or [], 'won': won, 'finished': finished}
    run_async(db_manager.execute_query_strict(
        "INSERT INTO wordle_games (date, player_id, player_name, attempts, guesses, won, finished) "
        "VALUES (%s, %s, %s, 0, %s, FALSE, FALSE) ON CONFLICT (date, player_id) DO NOTHING",
        (today, player_id, player_name, json.dumps([])),
    ))
    row = run_async(db_manager.execute_query_strict(
        "SELECT attempts, guesses, won, finished FROM wordle_games WHERE date=%s AND player_id=%s",
        (today, player_id),
    ))
    if not row:
        raise RuntimeError('Wordle game was not persisted')
    attempts, guesses, won, finished = row[0]
    return {'attempts': attempts, 'guesses': guesses or [], 'won': won, 'finished': finished}


def _telegram_edit_message(chat_id, message_id, text):
    if not message_id or not Settings or not Settings.TELEGRAM_BOT_TOKEN:
        return
    # web_app buttons are rejected by Telegram outside private chats (BUTTON_TYPE_INVALID) —
    # this edits the pinned GROUP message, so it needs the same start-deep-link workaround
    # used for the initial group post (see WordleHandlers._build_markup).
    markup = {
        "inline_keyboard": [[
            {"text": "🎮 Играть в Wordle", "url": f"https://t.me/{Settings.BOT_USERNAME}?start=wordle"}
        ]]
    }
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{Settings.TELEGRAM_BOT_TOKEN}/editMessageText",
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "parse_mode": "HTML",
                "reply_markup": markup,
            },
            timeout=10,
        )
        if not resp.ok:
            logger.error(f"Wordle: editMessageText failed: {resp.status_code} {resp.text}")
    except Exception as e:
        logger.error(f"Wordle: editMessageText request error: {e}")


def _refresh_wordle_message(today):
    daily = run_async(db_manager.execute_query(
        "SELECT chat_id, message_id FROM wordle_daily WHERE date=%s", (today,)
    ))
    if not daily:
        return
    chat_id, message_id = daily[0]
    games = run_async(db_manager.execute_query(
        "SELECT player_name, attempts, won, guesses FROM wordle_games "
        "WHERE date=%s AND finished=TRUE ORDER BY finished_at ASC", (today,)
    ))
    rows = []
    for player_name, attempts, won, guesses in (games or []):
        all_marks = [g['marks'] for g in (guesses or [])]
        rows.append((player_name or 'Игрок', attempts, won, all_marks))
    text = build_message_text(rows)
    _telegram_edit_message(chat_id, message_id, text)


def _apply_wordle_reward(player_id, player_name, today, won, attempts):
    player = run_async(player_service.get_player(player_id))
    if not player:
        player = run_async(player_service.create_player(player_id, player_name))

    if won:
        last_played = getattr(player, 'wordle_last_played_date', None)
        last_date = last_played.date() if last_played is not None else None
        if last_date is not None and (today - last_date).days == 1:
            new_streak = getattr(player, 'wordle_streak', 0) + 1
        else:
            new_streak = 1
        player.wordle_streak = new_streak
        player.wordle_max_streak = max(getattr(player, 'wordle_max_streak', 0), new_streak)
        player.wordle_wins = getattr(player, 'wordle_wins', 0) + 1
        reward = max(10, (MAX_ATTEMPTS + 1 - attempts) * 15)
        # pisunchik_data.coins is bigint — keep integer math, matching the casino routes above.
        player.coins = int(getattr(player, 'coins', 0)) + reward
        try:
            _boss = get_boss_service() if get_boss_service else None
            if _boss:
                run_async(_boss.deal_damage(player_id, player_name, 'wordle',
                                            BOSS_DAMAGE['wordle'] + 2 * (MAX_ATTEMPTS - attempts)))
        except Exception as _e:
            logger.warning(f"Boss hook (wordle) failed: {_e}")
    else:
        player.wordle_streak = 0

    player.wordle_played = getattr(player, 'wordle_played', 0) + 1
    player.wordle_last_played_date = datetime.now(timezone.utc)
    run_async(player_service.save_player(player))
    return int(player.coins), player.wordle_streak


@app.route('/miniapp/wordle')
def wordle_page():
    return send_from_directory('.', 'wordle.html')


@app.route('/miniapp/api/wordle/today', methods=['GET'])
def wordle_today():
    if not db_manager:
        return jsonify({'success': False, 'error': 'Database not available'}), 503
    user = _validate_init_data(request.args.get('init_data', ''))
    if not user:
        return jsonify({'success': False, 'error': 'invalid_auth'}), 401
    player_id = user['id']
    player_name = user.get('first_name') or user.get('username') or 'Игрок'

    today, target = _current_puzzle()

    game = _get_or_create_game(today, player_id, player_name)
    player = run_async(player_service.get_player(player_id))
    return jsonify({
        'success': True,
        'data': {
            'word_length': WORD_LENGTH,
            'max_attempts': MAX_ATTEMPTS,
            'attempts': game['attempts'],
            'guesses': game['guesses'],
            'finished': game['finished'],
            'won': game['won'],
            # Only reveal the word for a game that's already over.
            'target': target if game['finished'] else None,
            'player_name': player_name,
            'wordle_streak': getattr(player, 'wordle_streak', 0) if player else 0,
            'coins': int(player.coins) if player else 0,
        },
    })


@app.route('/miniapp/api/wordle/guess', methods=['POST'])
def wordle_guess():
    if not db_manager:
        return jsonify({'success': False, 'error': 'Database not available'}), 503
    data = request.json or {}
    user = _validate_init_data(data.get('init_data', ''))
    if not user:
        return jsonify({'success': False, 'error': 'invalid_auth'}), 401
    player_id = user['id']
    player_name = user.get('first_name') or user.get('username') or 'Игрок'

    guess = (data.get('guess') or '').strip().lower()
    if len(guess) != WORD_LENGTH or not re.fullmatch(r'[a-z]+', guess):
        return jsonify({'success': False, 'error': 'invalid_format'}), 400
    expected_attempts = data.get('expected_attempts')
    if expected_attempts is not None and (type(expected_attempts) is not int or not 0 <= expected_attempts < MAX_ATTEMPTS):
        return jsonify({'success': False, 'error': 'invalid_format'}), 400

    today, target = _current_puzzle()

    _get_or_create_game(today, player_id, player_name)
    try:
        game, already_finished = run_async(record_guess(
            db_manager, today, player_id, player_name, guess, target, expected_attempts))
    except ValueError:
        return jsonify({'success': False, 'error': 'not_a_word'}), 400
    if already_finished:
        return jsonify({'success': True, 'data': {
            'finished': True, 'won': game['won'], 'attempts': game['attempts'],
            'guesses': game['guesses'], 'already_finished': True, 'target': target,
        }})
    if game.get('duplicate'):
        return jsonify({'success': True, 'data': {
            'finished': False, 'won': False, 'attempts': game['attempts'],
            'guesses': game['guesses'], 'duplicate': True,
        }})

    guesses, attempts, won, finished = game['guesses'], game['attempts'], game['won'], game['finished']
    marks = guesses[-1]['marks']

    share_text = None
    coins = None
    wordle_streak = None
    if finished:
        coins, wordle_streak = _apply_wordle_reward(player_id, player_name, today, won, attempts)
        _refresh_wordle_message(today)
        share_text = build_share_text(today, attempts, won, [g['marks'] for g in guesses])

    return jsonify({'success': True, 'data': {
        'marks': marks, 'finished': finished, 'won': won, 'attempts': attempts,
        'guesses': guesses, 'duplicate': bool(game.get('duplicate')),
        'max_attempts': MAX_ATTEMPTS, 'target': target if finished else None,
        'share_text': share_text, 'coins': coins, 'wordle_streak': wordle_streak,
    }})


# ── Daily dungeon ─────────────────────────────────────────────────────────────
def _telegram_send(chat_id, text):
    if not Settings or not Settings.TELEGRAM_BOT_TOKEN:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{Settings.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_notification": True},
            timeout=10,
        )
    except Exception as e:
        logger.error(f"Dungeon: sendMessage failed: {e}")


def _dungeon_payload(state):
    from html import escape as _esc
    svc = get_dungeon_service()
    payload = {'view': svc.view(state), 'date': svc.today().strftime('%d.%m.%Y'), 'others': [], 'boss': None,
               'is_new': state.get('step', 0) == 0}
    try:
        payload['others'] = [{'line': svc.result_line(*r)} for r in run_async(svc.today_results())]
    except Exception as e:
        logger.warning(f"Dungeon: today_results failed: {e}")
    try:
        boss = get_boss_service() if get_boss_service else None
        ev = run_async(boss.get_active_event()) if boss else None
        if ev:
            payload['boss'] = {'hp': ev['hp'], 'max_hp': ev['max_hp'], 'rage': bool(ev.get('rage'))}
    except Exception as e:
        logger.warning(f"Dungeon: boss lookup failed: {e}")
    return payload


@app.route('/miniapp/dungeon')
def dungeon_page():
    return send_from_directory('.', 'dungeon.html')


@app.route('/miniapp/api/dungeon/state', methods=['GET'])
def dungeon_state():
    if not db_manager or not get_dungeon_service or not get_dungeon_service():
        return jsonify({'success': False, 'error': 'Database not available'}), 503
    user = _validate_init_data(request.args.get('init_data', ''))
    if not user:
        return jsonify({'success': False, 'error': 'invalid_auth'}), 401
    player_name = user.get('first_name') or user.get('username') or 'Игрок'
    svc = get_dungeon_service()
    state = run_async(svc.get_or_create_run(svc.today(), user['id'], player_name))
    return jsonify({'success': True, 'data': _dungeon_payload(state)})


@app.route('/miniapp/api/dungeon/act', methods=['POST'])
def dungeon_act():
    if not db_manager or not get_dungeon_service or not get_dungeon_service():
        return jsonify({'success': False, 'error': 'Database not available'}), 503
    data = request.json or {}
    user = _validate_init_data(data.get('init_data', ''))
    if not user:
        return jsonify({'success': False, 'error': 'invalid_auth'}), 401
    action = str(data.get('action') or '')[:40]
    player_id = user['id']
    player_name = user.get('first_name') or user.get('username') or 'Игрок'
    svc = get_dungeon_service()
    state, events = run_async(svc.act(player_id, player_name, action))

    # Boss event hooks: every cleared room chips at Pudginio, the mini-Pudge kill is a big hit.
    boss_res = None
    try:
        boss = get_boss_service() if get_boss_service else None
        if boss:
            if events['rooms_delta'] > 0:
                boss_res = run_async(boss.deal_damage(player_id, player_name, 'dungeon_room',
                                                      BOSS_DAMAGE['dungeon_room'] * events['rooms_delta']))
            if events['boss_killed_now']:
                boss_res = run_async(boss.deal_damage(player_id, player_name, 'dungeon_boss')) or boss_res
    except Exception as e:
        logger.warning(f"Dungeon: boss hook failed: {e}")

    if events['finished_now']:
        try:
            from html import escape as _esc
            rooms = state['rooms_cleared']
            if state['phase'] == 'won':
                line = f"🏰 {_esc(player_name)} прошёл данж: 10/10, мини-пуджик убит 👑"
            else:
                line = f"🏰 {_esc(player_name)} погиб в комнате {min(rooms + 1, 10)} данжа 💀"
            if boss_res:
                line += f" · Пуджинио: {boss_res['hp']}/{boss_res['max_hp']} HP"
            _telegram_send(Settings.CHAT_IDS['main'], line)
        except Exception as e:
            logger.warning(f"Dungeon: finish notice failed: {e}")

    return jsonify({'success': True, 'data': _dungeon_payload(state)})


@app.route('/miniapp/dog.jpg')
def serve_dog_image():
    try:
        return send_from_directory('.', 'dog.jpg')
    except FileNotFoundError:
        return '', 404

@app.route('/miniapp/audio/<path:filename>')
def serve_audio_files(filename):
    allowed_extensions = ['.mp3', '.ogg', '.wav', '.m4a']
    if any(filename.lower().endswith(ext) for ext in allowed_extensions):
        try:
            return send_from_directory('audio', filename)
        except FileNotFoundError:
            return '', 404
    return '', 404

@app.route('/miniapp/<path:filename>')
def serve_static_files(filename):
    allowed_extensions = ['.jpg', '.jpeg', '.png', '.gif', '.css', '.js', '.ico']
    if any(filename.lower().endswith(ext) for ext in allowed_extensions):
        try:
            return send_from_directory('.', filename)
        except FileNotFoundError:
            return '', 404
    return '', 404

@app.route('/miniapp/health')
def health_check():
    return jsonify({'status': 'healthy', 'timestamp': datetime.now(timezone.utc).isoformat(), 'database_ready': db_manager is not None})

@app.errorhandler(404)
def not_found(error):
    return jsonify({'error': 'Not found'}), 404

@app.errorhandler(500)
def internal_error(error):
    return jsonify({'error': 'Internal server error'}), 500

if __name__ == '__main__':
    if not os.path.exists('logs'):
        os.makedirs('logs')
    app.run(host='0.0.0.0', port=5000, debug=False, use_reloader=False)
