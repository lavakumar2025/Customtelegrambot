import os

# Function to safely load environment variables with fallbacks
def get_env(key, default=None, cast_type=str):
    value = os.environ.get(key)
    if value is None or value == "":
        return default
    if cast_type == bool:
        return value.lower() in ("true", "1", "t", "yes")
    return cast_type(value)

# Telegram Credentials
API_ID = get_env("API_ID", 1234567, int)
API_HASH = get_env("API_HASH", "your_api_hash")
SESSION_STRING = get_env("SESSION_STRING", "YOUR_USERBOT1_STRING_SESSION")

# Channel IDs
PRIVATE_CHANNEL_ID = get_env("PRIVATE_CHANNEL_ID", -1001234567890, int)
TARGET_CHANNEL_ID = get_env("TARGET_CHANNEL_ID", -100987654321, int)
CONVERTER_BOT = get_env("CONVERTER_BOT", "@your_converter_bot")

# Debug Settings
DEBUG_MODE = get_env("DEBUG_MODE", True, bool)
DEBUG_CHANNEL_ID = get_env("DEBUG_CHANNEL_ID", -1001234567890, int)

# Operational Modes
RUN_MODE = get_env("RUN_MODE", "LIVE")  # Options: 'LIVE' or 'TIMED'
START_TIME = get_env("START_TIME", "23:55")
END_TIME = get_env("END_TIME", "00:30")

# Operational Parameters
MAX_RETRIES = get_env("MAX_RETRIES", 3, int)
DELAY_BETWEEN_TASKS = get_env("DELAY_BETWEEN_TASKS", 5, int)