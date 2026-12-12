#!/usr/bin/env python3
"""Telegram shop bot: menu, hours, address, contact and orders.

- Customer: browse the menu, ask, place an order (name + phone) which is sent
  to the shop owner in Telegram.
- Owner: a password-protected panel to set the shop name, hours, address,
  contact number and menu items with prices.

Data lives in a JSON file and is mirrored to a pinned message in the owner's
chat, so a redeploy on an ephemeral disk doesn't lose the shop's menu.

Env:
  TELEGRAM_BOT_TOKEN   bot token (required)
  OWNER_CHAT_ID        the shop owner's Telegram id (required for the panel)
  WEBHOOK_URL          public https base url (omit for long polling)
  WEBHOOK_SECRET       optional webhook path secret
  DATA_PATH            json file path (default /tmp/shopbot/shop.json)
  PORT                 port to bind (default 8080)
"""
import json
import logging
import os
import re
import tempfile

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import shop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shop-bot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
OWNER = os.environ.get("OWNER_CHAT_ID", "")
DATA_PATH = os.environ.get("DATA_PATH") or os.path.join(tempfile.gettempdir(), "shopbot", "shop.json")
BACKUP_HEAD = "🗂 نسخة بيانات المحل"

store = shop.Store(DATA_PATH, int(OWNER) if OWNER.isdigit() else None)
engine = shop.Engine(store)

if not store.data["shop"].get("name"):
    store.data["shop"]["name"] = "عباد الرحمن"
    store.save()


def kb(rows):
    if not rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], callback_data=b["data"]) for b in row]
                                 for row in rows])


def to_actions(res):
    out = []
    for a in res:
        out.append((a["text"], kb(a.get("buttons")), a.get("to")))
    return out


async def send_actions(ctx, chat_id, actions, edit_msg=None):
    for text, markup, dest in actions:
        if dest == "owner":
            oid = store.owner_id()
            if oid:
                await ctx.bot.send_message(int(oid), text, parse_mode="Markdown")
            continue
        if edit_msg is not None:
            try:
                await edit_msg.edit_text(text, reply_markup=markup, parse_mode="Markdown")
                edit_msg = None
                continue
            except Exception:
                edit_msg = None
        await ctx.bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")


async def backup(ctx):
    """Mirror the shop data into one pinned message in the owner's chat."""
    owner = store.owner_id()
    if not owner:
        return
    payload = json.dumps(store.data, ensure_ascii=False)
    text = f"{BACKUP_HEAD}\n```json\n{payload}\n```"
    if len(text) > 4000:
        log.warning("backup too large (%s chars), skipped", len(text))
        return
    msg_id = store.data.get("backup_msg_id")
    try:
        if msg_id:
            await ctx.bot.edit_message_text(text, chat_id=int(owner), message_id=int(msg_id),
                                            parse_mode="Markdown")
            return
    except Exception:
        pass
    try:
        m = await ctx.bot.send_message(int(owner), text, parse_mode="Markdown",
                                       disable_notification=True)
        store.data["backup_msg_id"] = m.message_id
        store.save()
        await ctx.bot.pin_chat_message(int(owner), m.message_id, disable_notification=True)
    except Exception:
        log.exception("backup failed")


async def restore(ctx):
    """On a fresh container, rebuild the shop data from the pinned backup."""
    owner = store.owner_id()
    if not owner or os.path.exists(DATA_PATH):
        return
    try:
        chat = await ctx.bot.get_chat(int(owner))
        pinned = getattr(chat, "pinned_message", None)
        if not pinned or not pinned.text or BACKUP_HEAD not in pinned.text:
            return
        m = re.search(r"```json\s*(\{.*\})\s*```", pinned.text, re.S)
        if not m:
            return
        data = json.loads(m.group(1))
        store.data.update(data)
        store.save()
        log.info("restored shop data from pinned backup")
    except Exception:
        log.exception("restore failed")


async def post_init(app):
    await restore(app)


async def on_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if store.claim_owner(uid):
        log.info("owner claimed: %s", uid)
        await backup(ctx)
    engine.state(uid)["flow"] = None
    await send_actions(ctx, uid, to_actions(engine.main_menu(uid)))


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    username = update.effective_user.username or ""
    before = json.dumps(store.data, ensure_ascii=False, sort_keys=True)
    res = engine.handle(uid, None, update.message.text, username)
    await send_actions(ctx, uid, to_actions(res))
    if json.dumps(store.data, ensure_ascii=False, sort_keys=True) != before:
        await backup(ctx)


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    username = q.from_user.username or ""
    before = json.dumps(store.data, ensure_ascii=False, sort_keys=True)
    res = engine.handle(uid, q.data, None, username)
    await send_actions(ctx, uid, to_actions(res), edit_msg=q.message)
    if json.dumps(store.data, ensure_ascii=False, sort_keys=True) != before:
        await backup(ctx)


async def on_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "البوت بيعرض منيو المحل والمواعيد والعنوان، وبيستقبل أوردرات.\n"
        "دوس /start واختار من الأزرار.")


def main():
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")
    if not OWNER:
        log.warning("OWNER_CHAT_ID is not set: orders and the owner panel are disabled")

    app = Application.builder().token(TOKEN).post_init(post_init).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", on_start))
    app.add_handler(CommandHandler("help", on_help))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    hook = os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    if hook:
        port = int(os.environ.get("PORT", 8080))
        secret = os.environ.get("WEBHOOK_SECRET", "shop")
        app.run_webhook(listen="0.0.0.0", port=port, url_path=f"hook/{secret}",
                        webhook_url=f"{hook.rstrip('/')}/hook/{secret}",
                        drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)
    else:
        app.run_polling(drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
