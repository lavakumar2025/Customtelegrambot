import os
import asyncio
import re
from datetime import datetime, timedelta
from aiohttp import web, ClientSession
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError

# Import credentials and settings from configuser1.py
import configuser1 as cfg

PROCESSED_LINKS = set()
TASK_QUEUE = asyncio.Queue()

# Cancellation control for active running task
CURRENT_TASK = None
CANCEL_REQUESTED = False


class TaskCancelledException(Exception):
    """Custom exception raised when /cancel command is issued."""
    pass


# Initialize Telethon client
client = TelegramClient(
    StringSession(cfg.SESSION_STRING),
    cfg.API_ID,
    cfg.API_HASH,
    auto_reconnect=True,
    connection_retries=10
)


# ==========================================
# 0. RENDER HEALTH CHECK WEB SERVER & KEEP ALIVE
# ==========================================
async def handle_health_check(request):
    """Responds with 200 OK to keep Render Web Service alive."""
    return web.Response(text="Userbot 1 is running healthy!", status=200)


async def start_web_server():
    """Starts a minimal asynchronous HTTP server for Render's port check."""
    app = web.Application()
    app.router.add_get('/', handle_health_check)
    app.router.add_get('/health', handle_health_check)
    
    port = int(os.environ.get("PORT", 8080))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"  [🌐 WEB SERVER] Health check endpoint listening on port {port}")


async def self_ping_task():
    """
    Pings the app's own URL every 5 minutes to prevent Render from sleeping.
    Requires RENDER_EXTERNAL_URL environment variable or config setting.
    """
    render_url = os.environ.get("RENDER_EXTERNAL_URL") or getattr(cfg, "RENDER_EXTERNAL_URL", None)
    
    if not render_url:
        print("  [⚠️ KEEP ALIVE] RENDER_EXTERNAL_URL not set. Self-ping inactive.")
        print("  [💡 TIP] Add environment variable RENDER_EXTERNAL_URL=https://your-app.onrender.com")
        return

    print(f"  [⏰ KEEP ALIVE] Initializing self-ping worker for: {render_url}")
    
    async with ClientSession() as session:
        while True:
            await asyncio.sleep(300)  # Ping every 5 minutes (300 seconds)
            try:
                async with session.get(render_url) as resp:
                    print(f"  [🏓 KEEP ALIVE PING] Ping sent to {render_url} | Status: {resp.status}")
            except Exception as e:
                print(f"  [⚠️ KEEP ALIVE ERROR] Failed to ping URL: {e}")


async def log_msg(text):
    """
    Prints status to terminal, and forwards status log to DEBUG_CHANNEL_ID
    if DEBUG_MODE is set to True in configuser1.py.
    """
    print(text)
    
    if getattr(cfg, 'DEBUG_MODE', False) and getattr(cfg, 'DEBUG_CHANNEL_ID', None):
        try:
            formatted_text = f"<code>{text}</code>"
            await client.send_message(
                entity=cfg.DEBUG_CHANNEL_ID,
                message=formatted_text,
                parse_mode='html'
            )
        except Exception as e:
            print(f"[⚠️ DEBUG LOG ERROR] Failed to send log to debug channel: {e}")


def generate_custom_caption(bot_text):
    if not bot_text:
        return "<b>Bigg Boss Telugu</b>"

    # Extract Season (e.g., S10) and Episode (e.g., E01) dynamically
    se_match = re.search(r'S(\d{1,2})E(\d{1,3})', bot_text, re.IGNORECASE)
    if se_match:
        season_ep = f"S{int(se_match.group(1)):02d}E{int(se_match.group(2)):02d}"
    else:
        season_ep = ""

    # Extract Day information (e.g., Day 0, Day 1, Day 105)
    day_match = re.search(r'\b(Day\s*\d{1,3})\b', bot_text, re.IGNORECASE)
    day = day_match.group(1).title() if day_match else ""

    # Extract quality (e.g., 720p, 1080p)
    quality_match = re.search(r'(\d{3,4}p)', bot_text, re.IGNORECASE)
    quality = quality_match.group(1) if quality_match else ""

    # Extract file format (e.g., mkv, mp4)
    format_match = re.search(r'\b(mkv|mp4)\b', bot_text, re.IGNORECASE)
    file_format = format_match.group(1).lower() if format_match else ""

    # Combine quality and format (e.g., "1080p mp4")
    quality_and_format = f"{quality} {file_format}".strip()

    # Build final caption array dynamically
    caption_parts = ["Bigg Boss Telugu", season_ep, day, quality_and_format]
    final_caption = " ".join(filter(None, caption_parts))
    
    return f"<b>{final_caption}</b>"


def check_cancellation():
    """Raises exception immediately if /cancel command was issued."""
    global CANCEL_REQUESTED
    if CANCEL_REQUESTED:
        raise TaskCancelledException("Task manually cancelled via /cancel command.")


async def process_video_conversion(link_url):
    global CANCEL_REQUESTED
    await log_msg(f"\n  [🚀 WORKER START] Processing link: {link_url}")

    # Explicit list of fatal errors where retrying will NEVER work
    FATAL_ERRORS = [
        "CHANNEL_INVALID",
        "CHANNEL_PRIVATE",
        "CHAT_ADMIN_REQUIRED",
        "USER_IS_BLOCKED",
        "PEER_ID_INVALID",
        "INVITE_HASH_EXPIRED"
    ]

    # Standard bot status failure keywords
    FAILURE_KEYWORDS = [
        "process cancelled", 
        "cancelled", 
        "task failed", 
        "failed", 
        "error occurred",
        "invalid channel",
        "channel is invalid"
    ]

    # Keywords that indicate the bot is overloaded/busy
    OVERLOAD_KEYWORDS = [
        "bot is overloaded",
        "process running",
        "try after a few minutes",
        "avoid waiting time"
    ]

    for attempt in range(1, cfg.MAX_RETRIES + 1):
        try:
            check_cancellation()
            await log_msg(f"  [🔄 ATTEMPT {attempt}/{cfg.MAX_RETRIES}] Starting conversion workflow...")

            await log_msg(f"  [⏳ DELAY] Waiting {cfg.DELAY_BETWEEN_TASKS} seconds before sending to bot...")
            await asyncio.sleep(cfg.DELAY_BETWEEN_TASKS)
            check_cancellation()

            async with client.conversation(cfg.CONVERTER_BOT, timeout=1200) as conv:
                await log_msg(f"  [✉️ SENDING TO BOT] Forwarding link '{link_url}' to {cfg.CONVERTER_BOT}...")
                await conv.send_message(link_url)

                bot_reply = None
                overload_attempts = 0

                # LOOP UNTIL BOT STOPS BEING OVERLOADED AND GIVES BUTTONS
                while True:
                    check_cancellation()
                    await asyncio.sleep(2)
                    
                    await log_msg(f"  [📥 BOT RESPONSE] Waiting for response from {cfg.CONVERTER_BOT}...")
                    bot_reply = await conv.get_response()
                    check_cancellation()

                    reply_text = (bot_reply.text or "").strip()

                    # 1. Check if initial bot reply contains a fatal Telegram/bot error
                    if any(fatal_err.lower() in reply_text.lower() for fatal_err in FATAL_ERRORS):
                        await log_msg(
                            f"  [⛔ FATAL ERROR DETECTED] Telegram/Bot returned invalid channel or target error: "
                            f"'{reply_text}'. Aborting all retries and moving to next task!\n"
                        )
                        return

                    # 2. Check if the bot is overloaded
                    if any(overload_kw in reply_text.lower() for overload_kw in OVERLOAD_KEYWORDS) and not bot_reply.buttons:
                        overload_attempts += 1
                        await log_msg(
                            f"  [⚠️ BOT OVERLOADED] Received busy message (Wait #{overload_attempts}):\n"
                            f"      '{reply_text}'\n"
                            f"      ⏳ Waiting 5 seconds before retrying link..."
                        )
                        await asyncio.sleep(5)
                        check_cancellation()
                        
                        # Resend the link to trigger options again
                        await conv.send_message(link_url)
                        continue

                    # If we got buttons or non-overload message, break out of overload loop
                    break

                if bot_reply and bot_reply.buttons:
                    button_info = f"  [🔘 BUTTONS DETECTED] Total rows: {len(bot_reply.buttons)}\n"
                    for row_idx, row in enumerate(bot_reply.buttons):
                        row_labels = [btn.text for btn in row]
                        button_info += f"      Row {row_idx + 1}: {row_labels}\n"
                    
                    # Search specifically for 'Get TG Message' or default to Row 1, Col 1
                    target_row, target_col = 0, 0
                    found_target = False

                    for r_idx, row in enumerate(bot_reply.buttons):
                        for c_idx, btn in enumerate(row):
                            if "get tg message" in btn.text.lower():
                                target_row, target_col = r_idx, c_idx
                                found_target = True
                                break
                        if found_target:
                            break

                    selected_button = bot_reply.buttons[target_row][target_col]
                    button_info += f"  [👉 CLICKING BUTTON] Selecting: '{selected_button.text}' (Row {target_row + 1}, Col {target_col + 1})..."
                    await log_msg(button_info)
                    
                    # Click 'Get TG Message'
                    await bot_reply.click(target_row, target_col)
                else:
                    await log_msg("  [ℹ️ NO BUTTONS] Bot replied without inline buttons.")

                await log_msg("  [⏳ PROCESSING] Waiting for bot to download, process, and upload video...")
                video_response = None
                max_status_checks = 50
                bot_failed = False
                fatal_error_hit = False
                
                for check in range(max_status_checks):
                    check_cancellation()
                    response = await conv.get_response()
                    
                    if response.media:
                        await log_msg("  [🎥 MEDIA RECEIVED] Video file received successfully!")
                        video_response = response
                        break
                    else:
                        status_text = response.text.strip() if response.text else "[No text status]"
                        await log_msg(f"  [🔄 BOT STATUS UPDATE #{check + 1}]: {status_text}")

                        # 1. FATAL TELEGRAM ERROR CHECK
                        if any(fatal_err.lower() in status_text.lower() for fatal_err in FATAL_ERRORS):
                            await log_msg(
                                f"  [⛔ FATAL ERROR DETECTED] Bot reported fatal error: '{status_text}'. "
                                f"Stopping task immediately and moving to next item!\n"
                            )
                            fatal_error_hit = True
                            break

                        # 2. STANDARD FAILURE KEYWORDS CHECK
                        if any(keyword in status_text.lower() for keyword in FAILURE_KEYWORDS):
                            await log_msg(f"  [⚠️ CANCELLATION DETECTED] Bot status indicates task failure: '{status_text}'")
                            bot_failed = True
                            break

                if fatal_error_hit:
                    return  # Stop processing this link completely and advance queue

                if bot_failed:
                    await log_msg(f"  [❌ TASK FAILED ON ATTEMPT {attempt}] Retrying in 5 seconds...\n")
                    await asyncio.sleep(5)
                    continue

                if video_response and video_response.media:
                    raw_bot_text = video_response.text or ""
                    await log_msg(f"  [📝 RAW BOT CAPTION]: '{raw_bot_text}'")

                    custom_caption = generate_custom_caption(raw_bot_text)
                    await log_msg(f"  [🎨 CAPTION CREATED]: '{custom_caption}'")

                    await log_msg(f"  [📤 FORWARDING] Uploading video to target channel ID: {cfg.TARGET_CHANNEL_ID}...")
                    await asyncio.sleep(3)
                    check_cancellation()

                    await client.send_file(
                        entity=cfg.TARGET_CHANNEL_ID,
                        file=video_response.media,
                        caption=custom_caption,
                        parse_mode='html'
                    )
                    await log_msg("  [✅ SUCCESS] Video successfully posted to destination channel!\n")
                    return

                else:
                    await log_msg(f"  [❌ TIMED OUT / NO MEDIA ON ATTEMPT {attempt}] Retrying...\n")

        except TaskCancelledException as e:
            await log_msg(f"  [🛑 TASK CANCELLED] {e}\n  [⏩ ADVANCING] Moving directly to next queued item.")
            return

        except FloodWaitError as e:
            await log_msg(f"  [⛔ FLOOD WAIT] Telegram rate limit hit. Pausing for {e.seconds} seconds...\n")
            await asyncio.sleep(e.seconds)
        except Exception as e:
            await log_msg(f"  [💥 ERROR ON ATTEMPT {attempt}]: {e}\n")
            await asyncio.sleep(5)

    await log_msg(f"  [⛔ GAVE UP] Task failed after {cfg.MAX_RETRIES} attempts for link: {link_url}\n")


async def queue_worker():
    global CURRENT_TASK, CANCEL_REQUESTED
    while True:
        link_url = await TASK_QUEUE.get()
        CURRENT_TASK = link_url
        CANCEL_REQUESTED = False

        await log_msg(f"\n[📦 QUEUE STATUS] Processing item. Remaining in queue: {TASK_QUEUE.qsize()}")
        
        try:
            await process_video_conversion(link_url)
        finally:
            CURRENT_TASK = None
            CANCEL_REQUESTED = False
            TASK_QUEUE.task_done()
            await log_msg(f"[📦 QUEUE STATUS] Finished task. Remaining in queue: {TASK_QUEUE.qsize()}\n")


# ==========================================
# 1. COMMAND LISTENERS: /status & /cancel
# ==========================================
@client.on(events.NewMessage(chats=cfg.DEBUG_CHANNEL_ID, pattern=r'^/status$'))
async def status_command_handler(event):
    active_item = CURRENT_TASK if CURRENT_TASK else "None (Idle)"
    cancel_state = "YES" if CANCEL_REQUESTED else "NO"
    
    status_text = (
        "<b>Working fine userbot1</b>\n\n"
        "<code>"
        "==================================================\n"
        "  [🤖 USERBOT 1 INITIALIZED] Debug Logging Active\n"
        f"  [⚙️ RUN MODE]: {cfg.RUN_MODE} ({cfg.START_TIME} to {cfg.END_TIME})\n"
        f"  [📥 MONITORED CHANNEL ID]: {cfg.PRIVATE_CHANNEL_ID}\n"
        f"  [📤 DESTINATION CHANNEL ID]: {cfg.TARGET_CHANNEL_ID}\n"
        f"  [🤖 CONVERTER BOT]: {cfg.CONVERTER_BOT}\n"
        f"  [🛠️ DEBUG MODE]: {getattr(cfg, 'DEBUG_MODE', False)}\n"
        f"  [🏃 ACTIVE TASK]: {active_item}\n"
        f"  [🛑 CANCEL PENDING]: {cancel_state}\n"
        f"  [📦 PROCESSED LINKS COUNT]: {len(PROCESSED_LINKS)}\n"
        f"  [⏳ QUEUED TASKS PENDING]: {TASK_QUEUE.qsize()}\n"
        "=================================================="
        "</code>"
    )
    await event.reply(status_text, parse_mode='html')


@client.on(events.NewMessage(chats=cfg.DEBUG_CHANNEL_ID, pattern=r'^/cancel$'))
async def cancel_command_handler(event):
    global CANCEL_REQUESTED, CURRENT_TASK

    if not CURRENT_TASK:
        await event.reply("<code>[ℹ️ CANCEL] No task is currently running. Queue is idle.</code>", parse_mode='html')
        return

    CANCEL_REQUESTED = True
    await event.reply(
        f"<code>[🛑 CANCEL INITIATED] Cancellation requested for active task:\n{CURRENT_TASK}\n"
        f"Stopping current task and moving to next queued item...</code>",
        parse_mode='html'
    )


# ==========================================
# 2. AUTOMATIC MEMORY CLEANUP TASK (Runs at 00:31)
# ==========================================
async def auto_clear_memory_task():
    """
    Clears PROCESSED_LINKS set every night at 00:31 AM
    to prevent memory buildup during continuous server runs.
    """
    while True:
        now = datetime.now()
        target_time = now.replace(hour=0, minute=31, second=0, microsecond=0)
        
        # Safe day increment using timedelta (prevents ValueError on month-ends)
        if now >= target_time:
            target_time += timedelta(days=1)
            
        seconds_until_cleanup = (target_time - datetime.now()).total_seconds()
        await asyncio.sleep(seconds_until_cleanup)

        cleared_count = len(PROCESSED_LINKS)
        PROCESSED_LINKS.clear()
        await log_msg(f"[🧹 MEMORY CLEANUP] Automatically cleared {cleared_count} processed links at 00:31 AM.")


# ==========================================
# 3. PRIVATE CHANNEL LINK MONITORING
# ==========================================
@client.on(events.NewMessage(chats=cfg.PRIVATE_CHANNEL_ID, incoming=True, outgoing=True))
async def channel_message_handler(event):
    message_text = event.message.text or ""

    if cfg.RUN_MODE == 'TIMED':
        current_time = datetime.now().strftime("%H:%M")
        if not (cfg.START_TIME <= current_time <= cfg.END_TIME):
            return

    links = re.findall(r'https?://[^\s]+', message_text)
    
    for link_url in links:
        if link_url in PROCESSED_LINKS:
            await log_msg(f"[⚠️ SPAM GUARD] Link already processed/queued. Skipping: {link_url}")
            continue

        PROCESSED_LINKS.add(link_url)
        await TASK_QUEUE.put(link_url)
        await log_msg(f"[📌 TASK QUEUED] Added link to queue: {link_url} | Total pending: {TASK_QUEUE.qsize()}")


async def main():
    # Start web server to pass Render port binding checks
    await start_web_server()

    await client.start()

    init_summary = (
        "==================================================\n"
        "  [🤖 USERBOT 1 INITIALIZED] Render Ready\n"
        f"  [⚙️ RUN MODE]: {cfg.RUN_MODE}\n"
        f"  [📥 MONITORED CHANNEL ID]: {cfg.PRIVATE_CHANNEL_ID}\n"
        f"  [📤 DESTINATION CHANNEL ID]: {cfg.TARGET_CHANNEL_ID}\n"
        f"  [🛠️ DEBUG MODE]: {getattr(cfg, 'DEBUG_MODE', False)}\n"
        "=================================================="
    )
    await log_msg(init_summary)

    # Start background workers
    asyncio.create_task(queue_worker())
    asyncio.create_task(auto_clear_memory_task())
    asyncio.create_task(self_ping_task())

    await client.run_until_disconnected()

if __name__ == '__main__':
    asyncio.run(main())
