import os
import sys
import logging
from dotenv import load_dotenv

# Load environment variables from a .env file
load_dotenv()

logger = logging.getLogger(__name__)

class Settings:
    DB_CONFIG = {
        'dbname': os.getenv('DB_NAME', 'server-tg-pisunchik'),
        'user': os.getenv('DB_USER', 'postgres'),
        'host': os.getenv('DB_HOST', 'localhost'),
        'password': os.getenv('DB_PASSWORD', ''),
        'port': os.getenv('DB_PORT', 5432),
    }

    TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
    ADMIN_IDS = [741542965]  # Add more admin IDs if necessary
    CHAT_IDS = {
        'main': -1001294162183,
    }
    
    # AI configuration
    GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
    OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
    
    # Spotify configuration
    SPOTIFY_CLIENT_ID = os.getenv('SPOTIFY_CLIENT_ID')
    SPOTIFY_CLIENT_SECRET = os.getenv('SPOTIFY_CLIENT_SECRET')
    
    # Music bot configuration
    SONGS_BOT_TOKEN = os.getenv('SONGS_BOT_TOKEN')
    YOUR_CHAT_ID = os.getenv('YOUR_CHAT_ID', -1001294162183)  # Default to main chat
    MAX_ID = int(os.getenv('MAX_ID', 741542965))  # Default to admin ID
    PLAYER_IDS = {
        'MAX': MAX_ID,
        'YURA': int(os.getenv('YURA_ID', 742272644)),
        'BODYA': int(os.getenv('BODYA_ID', 855951767)),
    }
    
    # Database connection string
    DB_CONN_STRING = os.getenv('DB_CONN_STRING', f"postgresql://{os.getenv('DB_USER', 'postgres')}:{os.getenv('DB_PASSWORD', '')}@{os.getenv('DB_HOST', 'localhost')}:{os.getenv('DB_PORT', 5432)}/{os.getenv('DB_NAME', 'server-tg-pisunchik')}")

    # Alias used by aiogram v3 entry point
    DATABASE_URL = os.getenv('DATABASE_URL', f"postgresql://{os.getenv('DB_USER', 'postgres')}:{os.getenv('DB_PASSWORD', '')}@{os.getenv('DB_HOST', 'localhost')}:{os.getenv('DB_PORT', 5432)}/{os.getenv('DB_NAME', 'server-tg-pisunchik')}")
    REDIS_URL = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
    
    # File paths
    DOWNLOAD_DIR = os.getenv('DOWNLOAD_DIR', './downloads')
    STATE_FILE = os.getenv('STATE_FILE', './tournament_state.json')
    
    # Tournament configuration
    MATCHUP_TIMES = os.getenv('MATCHUP_TIMES', '12:00,18:00').split(',')
    MIN_VOTES_TO_FINALIZE = int(os.getenv('MIN_VOTES_TO_FINALIZE', 3))
    REMINDER_MINUTES_BEFORE = int(os.getenv('REMINDER_MINUTES_BEFORE', 30))
    
    # Playlists and participants (these should be configured in environment or separate config)
    PLAYLISTS = {
        # Add your playlist configurations here
        # Example: 'friend_name': 'spotify_playlist_url'
    }
    
    PARTICIPANTS = [
        # Add participant user IDs here
        # Example: 123456789, 987654321
    ]

    # Trivia broadcast configuration
    ANSWERS_BROADCAST_TIMEZONE = 'Europe/Berlin'  # CET/CEST timezone
    ANSWERS_BROADCAST_TIME_LOCAL = "23:00"  # 23:00 local time

    # MoltBot LLM configuration
    LOCAL_LLM_URL = os.getenv('LOCAL_LLM_URL', 'http://192.168.1.3:11434')
    LOCAL_LLM_MODEL = os.getenv('LOCAL_LLM_MODEL', 'qwen3.5-uncensored')

    # Together.ai (NSFW-capable model, used when Gemini would block) — kept as fallback
    # behind OpenRouter/Grok, which was tested to give direct opinions instead of
    # deflecting ("это спам/шиза") on race/politics topics per the persona's
    # "no taboos, always have an opinion" rule.
    TOGETHER_API_KEY = os.getenv('TOGETHER_API_KEY')
    TOGETHER_MODEL = os.getenv('TOGETHER_MODEL', 'moonshotai/Kimi-K3')

    # OpenRouter (primary persona-chat model — Grok, less prone to deflecting on
    # edgy topics than Qwen/Together; Together.ai above is the fallback on failure)
    OPENROUTER_API_KEY = os.getenv('OPENROUTER_API_KEY')
    # Qwen3.7-Max won the owner's blind pick over Qwen4-Max; DeepSeek V4 Pro is the fallback
    OPENROUTER_MODEL = os.getenv('OPENROUTER_MODEL', 'qwen/qwen3.7-max')
    # Thinking counts against this limit, and Qwen3.7-Max spends ~1600 tokens on it even at minimal effort
    OPENROUTER_MAX_TOKENS = 8000
    OPENROUTER_FALLBACK_MODELS = [m.strip() for m in os.getenv(
        'OPENROUTER_FALLBACK_MODELS', 'deepseek/deepseek-v4-pro-0813').split(',') if m.strip()]
    # OpenRouter moves to the next model when one errors, is rate-limited or refuses
    OPENROUTER_MODELS = [OPENROUTER_MODEL, *OPENROUTER_FALLBACK_MODELS]

    # Brave Search API
    BRAVE_API_KEY = os.getenv('BRAVE_API_KEY')

    # Wake-on-LAN / PC sleep control
    PC_MAC_ADDRESS = os.getenv('PC_MAC_ADDRESS', '')          # e.g. "AA:BB:CC:DD:EE:FF"
    PC_SSH_HOST = os.getenv('PC_SSH_HOST', '192.168.1.3')
    PC_SSH_USER = os.getenv('PC_SSH_USER', 'Spedy')
    PC_SSH_KEY = os.getenv('PC_SSH_KEY', os.path.expanduser('~/.ssh/id_ed25519'))
    OLLAMA_IDLE_SLEEP_MINUTES = int(os.getenv('OLLAMA_IDLE_SLEEP_MINUTES') or '15')
    ADMIN_TELEGRAM_ID = int(os.getenv('ADMIN_TELEGRAM_ID') or '0')

    # Wordle mini-app
    CASINO_WEB_APP_URL = os.getenv('CASINO_WEB_APP_URL', 'https://casino.spedymax.org/miniapp/slots')
    WORDLE_WEB_APP_URL = os.getenv('WORDLE_WEB_APP_URL', 'https://casino.spedymax.org/miniapp/wordle')
    DUNGEON_WEB_APP_URL = os.getenv('DUNGEON_WEB_APP_URL', 'https://casino.spedymax.org/miniapp/dungeon')
    # web_app inline buttons are only allowed in private chats (Telegram API restriction,
    # BUTTON_TYPE_INVALID otherwise) — group messages use this deep-link instead, which
    # opens a private chat with the bot and triggers the real web_app button there.
    BOT_USERNAME = os.getenv('BOT_USERNAME', 'ggallmute2_bot')

    @classmethod
    def validate(cls):
        """Validate required settings at startup. Call before bot starts."""
        missing = []
        if not cls.TELEGRAM_BOT_TOKEN:
            missing.append('TELEGRAM_BOT_TOKEN')
        if not cls.DB_CONFIG.get('password'):
            missing.append('DB_PASSWORD')
        if missing:
            logger.critical(f"Missing required environment variables: {', '.join(missing)}")
            sys.exit(1)
