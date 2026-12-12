# ads-bot

Telegram bot that turns a local shop's photos + copy into a 24 s vertical
1080x1920 MP4 video ad.

Shop owner sends: shop name, offer/message, phone, 2-8 photos (+ optional
logo). The bot replies immediately, shows progress, then sends the video.

Files:
- `bot.py` - Telegram conversation (webhook or long polling)
- `render_ad.py` - renderer: Ken Burns motion, crossfades, shaped Arabic text
  (Pillow Raqm, fallback arabic-reshaper + python-bidi), palette from the logo,
  end card with shop name and phone
- `make_music.py` - synthesises the royalty-free music bed (no samples)
- `Cairo-var.ttf`, `Tajawal-*.ttf` - Arabic fonts

Env: `TELEGRAM_BOT_TOKEN` (required), `WEBHOOK_URL`, `WEBHOOK_SECRET`, `PORT`.
Start: `python bot.py`.
