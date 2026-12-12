#!/usr/bin/env python3
"""Telegram bot: turns a shop's photos + copy into a vertical video ad.

Flow: /start -> shop name -> offer/message -> phone -> 2-8 photos (+ optional
logo) -> confirm -> renders 1080x1920 MP4 -> sends it back.

Runs either as a webhook (Render / any host with a public URL) or long polling
(local testing).

Env:
  TELEGRAM_BOT_TOKEN   bot token from BotFather (required)
  WEBHOOK_URL          public https base url, e.g. https://mybot.onrender.com
                       (omit to use long polling)
  WEBHOOK_SECRET       optional path secret
  PORT                 port to bind (default 8080)
"""
import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import render_ad
from make_music import make_music

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ads-bot")

BASE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(tempfile.gettempdir(), "adbot")
os.makedirs(WORK, exist_ok=True)
MUSIC = (os.path.join(BASE, "music.wav") if os.path.exists(os.path.join(BASE, "music.wav"))
         else os.path.join(WORK, "music.wav"))

NAME, OFFER, PHONE, MEDIA, CONFIRM = range(5)
MAX_PHOTOS = 40      # hard guard only; any real count is fine
MIN_PHOTOS = 2
MAX_SECONDS = 45     # total ad length cap
MIN_SCENE = 1.2      # seconds per photo at the shortest

# neutral lines used to fill scenes when the shop's message is short
FILLER = ["جودة تستاهل", "أسعار على قد الإيد", "مستنيينك", "اطلب دلوقتي"]

HELP = (
    "ابعتلي بيانات محلك وأنا أعملك إعلان فيديو جاهز للنشر.\n\n"
    "المطلوب:\n"
    "١) اسم المحل\n"
    "٢) العرض أو الرسالة اللي عايزها في الإعلان\n"
    "٣) رقم التواصل\n"
    "٤) من ٢ لـ ٨ صور للمحل أو المنتجات (واللوجو لو موجود)\n\n"
    "الفيديو بيطلع عمودي 1080×1920 مدته ٢٠-٣٠ ثانية، بجودة عالية.\n"
    "اكتب /new في أي وقت تبدأ من الأول، و/help للمساعدة."
)


def jobs_dir(uid):
    d = os.path.join(WORK, str(uid))
    os.makedirs(d, exist_ok=True)
    return d


def clean(text, limit=90):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    return text[:limit]


def split_phrases(text, want=3):
    """Split the shop's message into a few short on-screen lines."""
    parts = [p.strip() for p in re.split(r"[\.\!\?\n،,]+", text) if p.strip()]
    out = []
    for p in parts:
        if len(p) <= 34:
            out.append(p)
        else:  # break long phrases on spaces
            words, cur = p.split(), ""
            for w in words:
                if len(cur) + len(w) + 1 <= 32:
                    cur = (cur + " " + w).strip()
                else:
                    out.append(cur)
                    cur = w
            if cur:
                out.append(cur)
    return out[:want]


def build_config(job, out_path, duration=None):
    """Turn the collected job data into a render_ad config.

    Every photo gets a scene. The per-scene time shrinks as the count grows so
    the ad stays short; past the length cap, evenly spaced photos are kept.
    """
    photos = list(job["photos"])
    n = len(photos)
    scene = max(MIN_SCENE, min(7.0, 26.0 / max(n, 4)))
    if scene * n > MAX_SECONDS:
        keep = max(2, int(MAX_SECONDS / MIN_SCENE) - 1)   # -1 leaves room for the end card
        step = n / keep
        photos = [photos[int(i * step)] for i in range(keep)]
        n = len(photos)
        scene = MIN_SCENE
    fade = min(0.7, scene * 0.25)
    total = round(scene * (n + 1), 2)          # photos + end card

    phrases = split_phrases(job["offer"], want=6)
    motions = [
        {"z0": 1.0, "z1": 1.12, "dx": 0.3},
        {"z0": 1.12, "z1": 1.0, "dy": -0.2},
        {"z0": 1.0, "z1": 1.14, "dx": -0.3},
        {"z0": 1.10, "z1": 1.0, "dx": 0.2, "dy": 0.2},
        {"z0": 1.02, "z1": 1.14, "dy": 0.25},
    ]
    scenes = []
    pi = 0
    for i in range(n):
        if pi < len(phrases):
            head = phrases[pi]
            pi += 1
        elif scene >= 2.2 and i % 3 == 2:
            head = FILLER[(i // 3) % len(FILLER)]
        else:
            head = None
        sub = None
        if i == 0 and pi < len(phrases):
            sub = phrases[pi]
            pi += 1
        scenes.append({"image": photos[i], "headline": head, "sub": sub,
                       "motion": motions[i % len(motions)]})
    scenes.append({"type": "card"})
    return {
        "business": job["name"],
        "tagline": job.get("tagline") or "",
        "offer": job["offer"][:60],
        "phone": job["phone"],
        "logo": job.get("logo"),
        "duration": duration or total,
        "crossfade": fade,
        "music": MUSIC,
        "out": out_path,
        "scenes": scenes,
    }


async def render_job(job, status_msg, ctx):
    """Render in a worker thread, updating the status message."""
    if not os.path.exists(MUSIC):
        log.info("generating music bed")
        await asyncio.get_running_loop().run_in_executor(None, make_music, MUSIC, 30)
    cfg = build_config(job, job["out"])
    loop = asyncio.get_running_loop()
    last = {"t": 0.0, "pct": -1}

    def progress(f, total):
        now = time.time()
        pct = int(100 * f / total)
        if now - last["t"] < 15 or pct == last["pct"]:
            return
        last["t"] = now
        last["pct"] = pct

        async def _edit():
            try:
                await status_msg.edit_text(f"بجهّز الفيديو… {pct}%")
            except Exception:
                pass

        asyncio.run_coroutine_threadsafe(_edit(), loop)

    await loop.run_in_executor(
        None, lambda: render_ad.render(cfg, job["out"], music=MUSIC, progress=progress))
    return job["out"]


# --------------------------------------------------------------- conversation
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ctx.user_data.clear()
    jobs_dir(uid)
    await update.message.reply_text(
        "أهلاً! هنعمل إعلان فيديو لمحلك في دقيقتين.\n\n"
        "اكتب اسم المحل زي ما عايزه يظهر في الفيديو:")
    return NAME


async def got_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name = clean(update.message.text, 40)
    if len(name) < 2:
        await update.message.reply_text("اكتب اسم المحل من فضلك.")
        return NAME
    ctx.user_data["name"] = name
    await update.message.reply_text(
        "تمام. اكتب العرض أو الرسالة اللي عايزها في الإعلان\n"
        "(مثال: خصم ٢٠٪ على كل المشروبات طول الأسبوع)")
    return OFFER


async def got_offer(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    offer = clean(update.message.text, 120)
    if len(offer) < 4:
        await update.message.reply_text("اكتب العرض أو الرسالة اللي تظهر في الإعلان.")
        return OFFER
    ctx.user_data["offer"] = offer
    await update.message.reply_text("اكتب رقم التواصل اللي يظهر في آخر الفيديو:")
    return PHONE


async def got_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    raw = clean(update.message.text, 24)
    digits = re.sub(r"[^\d+]", "", raw)
    if len(re.sub(r"\D", "", digits)) < 8:
        await update.message.reply_text("الرقم مش مظبوط. اكتبه بالأرقام زي 01012345678.")
        return PHONE
    ctx.user_data["phone"] = raw
    ctx.user_data["photos"] = []
    await update.message.reply_text(
        "ابعت صور المحل أو المنتجات، صورة صورة (٢ على الأقل، ومفيش حد أقصى).\n"
        "كل صورة بتاخد مشهد في الفيديو، وكل ما الصور تزيد المشهد بيقصر عشان الفيديو يفضل قصير.\n"
        "لو عندك لوجو ابعته كـ ملف (Document) وهستخدم ألوانه في الفيديو.\n\n"
        "لما تخلص اضغط الزرار تحت.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("خلصت الصور ✅", callback_data="done_photos")]]))
    return MEDIA


async def got_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    photos = ctx.user_data.setdefault("photos", [])
    if len(photos) >= MAX_PHOTOS:
        await msg.reply_text(f"وصلت للحد الأقصى ({MAX_PHOTOS} صورة). اضغط \"خلصت الصور\".")
        return MEDIA
    tg_file = msg.photo[-1] if msg.photo else msg.document
    if tg_file is None:
        await msg.reply_text("ابعت الصور كصور أو ملفات.")
        return MEDIA
    path = os.path.join(jobs_dir(msg.chat_id), f"img{len(photos):02d}.jpg")
    f = await tg_file.get_file()
    await f.download_to_drive(path)
    photos.append(path)
    n = len(photos)
    hint = "" if n >= MIN_PHOTOS else f"\nمحتاج {MIN_PHOTOS - n} صور كمان على الأقل."
    await msg.reply_text(f"تم استلام صورة ({n}).{hint}")
    return MEDIA


async def got_logo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    tg_file = msg.document or (msg.photo[-1] if msg.photo else None)
    if tg_file is None:
        return MEDIA
    path = os.path.join(jobs_dir(msg.chat_id), "logo.png")
    f = await tg_file.get_file()
    await f.download_to_drive(path)
    ctx.user_data["logo"] = path
    await msg.reply_text("استلمت اللوجو، هستخدم ألوانه في الفيديو.")
    return MEDIA


async def done_photos(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    photos = ctx.user_data.get("photos") or []
    if len(photos) < MIN_PHOTOS:
        await q.message.reply_text(f"محتاج {MIN_PHOTOS} صور على الأقل.")
        return MEDIA
    d = ctx.user_data
    await q.message.reply_text(
        "ده اللي هعمله:\n\n"
        f"• المحل: {d['name']}\n"
        f"• الرسالة: {d['offer']}\n"
        f"• التواصل: {d['phone']}\n"
        f"• الصور: {len(photos)}\n"
        f"• اللوجو: {'موجود' if d.get('logo') else 'مش موجود'}\n\n"
        f"الفيديو هيطلع حوالي {int(round(min(MAX_SECONDS, max(MIN_SCENE, min(7.0, 26.0 / max(len(photos), 4))) * (len(photos) + 1))))} ثانية، عمودي 1080×1920.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("ابدأ التصميم 🎬", callback_data="render"),
            InlineKeyboardButton("ابدأ من الأول", callback_data="restart")]]))
    return CONFIRM


async def do_render(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    d = ctx.user_data
    out = os.path.join(jobs_dir(q.message.chat_id), f"ad-{uuid.uuid4().hex[:8]}.mp4")
    status = await q.message.reply_text("بجهّز الفيديو… 0%")
    await ctx.bot.send_chat_action(q.message.chat_id, ChatAction.UPLOAD_VIDEO)
    try:
        path = await render_job({"name": d["name"], "offer": d["offer"], "phone": d["phone"],
                                 "photos": d["photos"], "logo": d.get("logo"),
                                 "tagline": d.get("tagline", ""), "out": out},
                                status, ctx)
    except Exception:
        log.exception("render failed")
        await status.edit_text("حصلت مشكلة وأنا بجهّز الفيديو. جرّب تاني أو ابعتلي /new.")
        return ConversationHandler.END
    await status.edit_text("الفيديو جاهز ✅")
    with open(path, "rb") as fh:
        await ctx.bot.send_video(
            q.message.chat_id, fh, caption=f"إعلان {d['name']} — جاهز للنشر",
            width=1080, height=1920, duration=24, supports_streaming=True)
    shutil.rmtree(jobs_dir(q.message.chat_id), ignore_errors=True)
    await q.message.reply_text("لو عايز تعديل أو إعلان تاني اكتب /new.")
    return ConversationHandler.END


async def restart(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    shutil.rmtree(jobs_dir(q.message.chat_id), ignore_errors=True)
    ctx.user_data.clear()
    await q.message.reply_text("تمام، نبدأ من الأول. اكتب اسم المحل:")
    return NAME


async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.clear()
    await update.message.reply_text("اتلغى. اكتب /new لو عايز تبدأ من جديد.")
    return ConversationHandler.END


async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP)


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")

    app = Application.builder().token(token).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start), CommandHandler("new", start)],
        states={
            NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_name)],
            OFFER: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_offer)],
            PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_phone)],
            MEDIA: [
                MessageHandler(filters.PHOTO, got_photo),
                MessageHandler(filters.Document.IMAGE, got_logo),
                CallbackQueryHandler(done_photos, pattern="^done_photos$"),
            ],
            CONFIRM: [
                CallbackQueryHandler(do_render, pattern="^render$"),
                CallbackQueryHandler(restart, pattern="^restart$"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("help", help_cmd)],
        allow_reentry=True,
    )
    app.add_handler(conv)
    app.add_handler(CommandHandler("help", help_cmd))

    hook = os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    if hook:
        port = int(os.environ.get("PORT", 8080))
        secret = os.environ.get("WEBHOOK_SECRET", "ads")
        app.run_webhook(
            listen="0.0.0.0", port=port,
            url_path=f"hook/{secret}",
            webhook_url=f"{hook.rstrip('/')}/hook/{secret}",
            drop_pending_updates=False,
            allowed_updates=Update.ALL_TYPES,
        )
    else:
        app.run_polling(drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
