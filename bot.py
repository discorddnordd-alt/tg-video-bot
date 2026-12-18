import os
import re
import uuid
import asyncio
import shutil
import tempfile
import logging
from urllib.parse import urlparse

import yt_dlp
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

load_dotenv()
BOT_TOKEN = os.environ["BOT_TOKEN"]

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

MAX_FILE_SIZE = 49 * 1024 * 1024  # Telegram bot upload limit ~50MB
MAX_CONCURRENT = 3
COOKIES_FILE = os.environ.get("COOKIES_FILE") or None
_semaphore = asyncio.Semaphore(MAX_CONCURRENT)
_active_downloads: dict[int, str] = {}
_last_edit = {"t": 0.0}
_file_ids: dict[str, str] = {}  # token -> telegram file_id for re-send

URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?"
    r"(?:instagram\.com|facebook\.com|fb\.watch|youtube\.com|youtu\.be|"
    r"tiktok\.com|twitter\.com|x\.com|twitch\.tv|reddit\.com|pinterest\.com|"
    r"snapchat\.com|dailymotion\.com|vimeo\.com|likee\.video|kwai\.com|"
    r"threads\.net|bilibili\.com|soundcloud\.com|t\.me)"
    r"[^\s\)\]\>\"']+",
    re.IGNORECASE,
)

GENERIC_URL_RE = re.compile(r"https?://[^\s\)\]\>\"']+", re.IGNORECASE)

START_TEXT = (
    "<b>🎬 بوت تحميل الفيديوهات</b>\n\n"
    "أرسل لي رابط أي فيديو وسأحمّله لك مباشرة! 📥\n\n"
    "<b>✅ المنصات المدعومة:</b>\n"
    "• Instagram (ريلز ومنشورات)\n"
    "• Facebook (ريلز وفيديوهات)\n"
    "• YouTube (فيديوهات وشورتس)\n"
    "• TikTok، Twitter/X، Twitch وغيرها\n\n"
    "<b>📌 طريقة الاستخدام:</b>\n"
    "انسخ الرابط من التطبيق أو المتصفح وأرسله هنا كرسالة عادية.\n"
    "حتى لو أرسلته داخل نص أو كإعادة توجيه، سألتقطه تلقائياً.\n\n"
    "⚠️ <i>ملاحظة: الفيديوهات أكبر من 50 ميغا لا يمكن إرسالها.</i>"
)

HELP_TEXT = (
    "<b>ℹ️ كيفية الاستخدام</b>\n\n"
    "1️⃣ انسخ رابط الفيديو من التطبيق (Instagram / Facebook / YouTube...)\n"
    "2️⃣ الصقه هنا في البوت كرسالة\n"
    "3️⃣ انتظر ثواني وسأرسل لك الفيديو جاهزاً ✅\n\n"
    "💡 <b>نصائح:</b>\n"
    "• يمكنك إرسال الرابط داخل أي نص\n"
    "• إعادة توجيه رسالة تحتوي على رابط تعمل أيضاً\n"
    "• لا حاجة لأي أوامر — فقط أرسل الرابط\n\n"
    "📋 الأوامر:\n"
    "/start - قائمة البداية\n"
    "/cancel - إلغاء التحميل الجاري\n"
    "/help - هذه المساعدة"
)

KIND_RESPONSES = [
    "أرسل لي رابط الفيديو وسأحمّله لك فوراً 🎬",
    "لم أجد رابطاً في رسالتك — الصق رابط الفيديو من التطبيق 📎",
    "أهلاً! أنا بوت تحميل الفيديوهات. أرسل الرابط هنا وسأعالجه ✅",
]


def normalize_url(raw: str) -> str:
    url = raw.strip().strip(".,;:!؟،")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def extract_url(update: Update) -> str | None:
    """Find a downloadable URL in text, caption, or forwarded content."""
    msg = update.message
    if msg is None:
        return None

    candidates: list[str] = []

    if msg.text:
        candidates.append(msg.text)
    if msg.caption:
        candidates.append(msg.caption)

    # Forwarded messages: original text/caption often lives here
    fwd = getattr(msg, "forward_origin", None)
    if fwd is not None:
        for attr in ("message",):
            inner = getattr(fwd, attr, None)
            if inner is None and hasattr(fwd, "chat"):
                inner = getattr(fwd, "sender_chat", None)
        # python-telegram-bot stores hidden sender name; try common attrs
        for attr in ("text", "caption"):
            v = getattr(fwd, attr, None)
            if v:
                candidates.append(v)

    for text in candidates:
        m = URL_RE.search(text)
        if m:
            return normalize_url(m.group(0))

    # Fallback: any http link
    for text in candidates:
        m = GENERIC_URL_RE.search(text)
        if m:
            return normalize_url(m.group(0))

    return None


def get_ydl_opts(status_msg, loop):
    ffmpeg_path = None
    try:
        import imageio_ffmpeg
        ffmpeg_path = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass

    def progress_hook(d):
        import time
        now = time.time()
        if d["status"] == "downloading" and now - _last_edit["t"] < 3:
            return
        if d["status"] == "downloading":
            _last_edit["t"] = now
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes", 0)
            pct = (downloaded / total * 100) if total else 0
            speed = d.get("_speed_str", "")
            eta = d.get("_eta_str", "")
            text = (
                f"⏳ <b>جارٍ التحميل...</b>\n\n"
                f"📊 التقدم: <b>{pct:.0f}%</b>\n"
                f"⚡ السرعة: {speed}\n"
                f"⏱️ المتبقي: {eta}"
            )
            asyncio.run_coroutine_threadsafe(
                status_msg.edit_text(text, parse_mode="HTML"), loop
            )
        elif d["status"] == "finished":
            _last_edit["t"] = now
            text = "🔄 <b>جارٍ تجهيز الفيديو...</b>"
            asyncio.run_coroutine_threadsafe(
                status_msg.edit_text(text, parse_mode="HTML"), loop
            )

    return {
        "format": "bv*+ba/b[ext=mp4]/b[ext=mp4]/b",
        "outtmpl": os.path.join(tempfile.gettempdir(), "tgdl_%(id)s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "restrictfilenames": True,
        "merge_output_format": "mp4",
        "ffmpeg_location": ffmpeg_path,
        "cookiefile": COOKIES_FILE,
        "progress_hooks": [progress_hook],
    }


def clean_title(title: str) -> str:
    t = re.sub(
        r"[\d][\d.,]*\s*[KMBkmb]?\s*"
        r"(views?|reactions?|comments?|likes?|shares?|plays?)\b",
        "",
        title,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"[·|•]+", " ", t)
    t = re.sub(r"\[[^\]]*\]", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—|·•")
    return t or "video"


def run_download(url: str, status_msg, loop) -> tuple[str | None, str]:
    """Blocking download via yt-dlp. Returns (filepath, title)."""
    opts = get_ydl_opts(status_msg, loop)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = clean_title(info.get("title") or info.get("fulltitle") or "video")
        if info.get("entries"):
            info = info["entries"][0]
            title = clean_title(info.get("title") or title)
        # find the produced file
        vid_id = info.get("id", "unknown")
        ext = info.get("ext", "mp4")
        # yt-dlp may produce different ext after merge; glob fallback
        import glob
        pattern = os.path.join(tempfile.gettempdir(), f"tgdl_{vid_id}.*")
        files = [f for f in glob.glob(pattern) if os.path.isfile(f)]
        if not files:
            return None, title
        return max(files, key=os.path.getsize), title


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE, url: str):
    chat_id = update.effective_chat.id
    user = update.effective_user

    if user.id in _active_downloads:
        await update.message.reply_text(
            "⏳ لديك تحميل جارٍ بالفعل. انتظر اكتماله أو أرسل /cancel",
            parse_mode="HTML",
        )
        return

    status_msg = await update.message.reply_text(
        "🔍 <b>جارٍ تحليل الرابط...</b>", parse_mode="HTML"
    )
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)

    _active_downloads[user.id] = url
    loop = asyncio.get_event_loop()
    filepath = None
    title = "video"

    try:
        async with _semaphore:
            filepath, title = await loop.run_in_executor(
                None, run_download, url, status_msg, loop
            )
    except yt_dlp.utils.DownloadError as e:
        logger.warning("Download error: %s", e)
        await status_msg.edit_text(
            "❌ <b>تعذّر تحميل هذا الرابط</b>\n\n"
            "قد يكون:\n"
            "• الرابط غير صحيح أو منتهي\n"
            "• المحتوى خاص أو محذوف\n"
            "• المنصة غير مدعومة\n\n"
            "جرّب رابطاً آخر 🙏",
            parse_mode="HTML",
        )
        return
    except Exception as e:
        logger.exception("Unexpected error")
        await status_msg.edit_text(
            f"❌ <b>حدث خطأ غير متوقع</b>\n\n<code>{str(e)[:200]}</code>",
            parse_mode="HTML",
        )
        return
    finally:
        _active_downloads.pop(user.id, None)

    if not filepath or not os.path.exists(filepath):
        await status_msg.edit_text(
            "❌ <b>لم يتم العثور على الملف بعد التحميل</b>\n\n"
            "قد تكون المنصة تتطلب تسجيل دخول. جرّب رابطاً آخر.",
            parse_mode="HTML",
        )
        return

    size = os.path.getsize(filepath)
    if size > MAX_FILE_SIZE:
        os.remove(filepath)
        await status_msg.edit_text(
            f"⚠️ <b>الفيديو كبير جداً</b>\n\n"
            f"حجم الملف: {size / 1024 / 1024:.0f} ميغا\n"
            "الحد الأقصى المسموح: 49 ميغا\n\n"
            "💡 جرّب فيديو أقصر أو بجودة أقل.",
            parse_mode="HTML",
        )
        return

    caption = f"🎬 <b>{title[:900]}</b>"
    token = uuid.uuid4().hex[:12]
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔗 فتح الرابط الأصلي", url=url),
            InlineKeyboardButton("💾 حفظ كملف", callback_data=f"sf:{token}"),
        ]
    ])
    try:
        await status_msg.edit_text("📤 <b>جارٍ الإرسال...</b>", parse_mode="HTML")
        with open(filepath, "rb") as f:
            sent = await context.bot.send_video(
                chat_id=chat_id,
                video=f,
                caption=caption,
                parse_mode="HTML",
                supports_streaming=True,
                reply_markup=keyboard,
                read_timeout=120,
                write_timeout=120,
            )
        if sent.video:
            _file_ids[token] = sent.video.file_id
            if len(_file_ids) > 200:
                for k in list(_file_ids)[:100]:
                    _file_ids.pop(k, None)
        await status_msg.delete()
    except Exception as e:
        logger.exception("Send error")
        # Fallback: send as document
        try:
            with open(filepath, "rb") as f:
                await context.bot.send_document(
                    chat_id=chat_id,
                    document=f,
                    caption=caption,
                    parse_mode="HTML",
                )
            await status_msg.delete()
        except Exception:
            await status_msg.edit_text(
                "❌ فشل إرسال الملف. حاول مرة أخرى.", parse_mode="HTML"
            )
    finally:
        try:
            os.remove(filepath)
        except OSError:
            pass


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = extract_url(update)
    if url:
        await handle_url(update, context, url)
    else:
        idx = hash(update.effective_user.id) % len(KIND_RESPONSES)
        await update.message.reply_text(
            KIND_RESPONSES[idx], parse_mode="HTML"
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(START_TEXT, parse_mode="HTML")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT, parse_mode="HTML")


async def on_save_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    token = q.data.split(":", 1)[1]
    file_id = _file_ids.get(token)
    if not file_id:
        await q.message.reply_text("⚠️ هذا الملف لم يعد متاحاً. أعد إرسال الرابط.")
        return
    try:
        await context.bot.send_document(
            chat_id=q.message.chat_id,
            document=file_id,
            caption=q.message.caption_html,
            parse_mode="HTML",
        )
    except Exception:
        await q.message.reply_text("❌ فشل إعادة إرسال الملف.")


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid in _active_downloads:
        await update.message.reply_text("⚠️ لا يمكن إيقاف التحميل الجاري حالياً.")
    else:
        await update.message.reply_text("لا يوجد تحميل جارٍ.")


def start_health_server():
    """Tiny HTTP server so hosts (Render etc.) can ping /health and keep the
    free instance awake. Runs in a daemon thread alongside the bot."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    port = int(os.environ.get("PORT", "8080"))
    threading.Thread(
        target=lambda: ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever(),
        daemon=True,
    ).start()
    logger.info("Health server on port %s", port)


def main():
    start_health_server()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .read_timeout(120)
        .write_timeout(120)
        .connect_timeout(60)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(on_save_file, pattern=r"^sf:"))
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND | filters.CAPTION & ~filters.COMMAND,
            on_message,
        )
    )

    logger.info("Bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
