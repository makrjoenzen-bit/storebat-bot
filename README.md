# Telegram Digital Store Bot

Single-container Aiogram 3 store: StoreBat Reseller API + custom products, SQLite, Sham Cash / Binance Pay / USDT TRC-20, channel gate, referrals, notify-me.

بوت متجر رقمي على تيليجرام (حاوية واحدة): StoreBat + منتجات خاصة، بوابة اشتراك، دعوات، تنبيه التوفر.

---

## Setup / الإعداد

```bash
cp .env.example .env
# Edit BOT_TOKEN, ADMIN_IDS, FERNET_KEY, STOREBAT_API_KEY
# Set REQUIRED_CHANNEL_ID + REQUIRED_CHANNEL_URL (bot MUST be channel ADMIN)
pip install -r requirements.txt
python bot.py
# or
docker compose up -d --build
```

**Docker data volume:** the image entrypoint runs as root only long enough to
`chown -R bot:bot /app/data` (uid **10001**), then `gosu bot` runs the app.
A clean `docker compose up` on a fresh `./data` mount creates `store.db` and
`data/backups/`. Do not set `user:` in compose — that would skip the chown.

**Generate FERNET_KEY** (store separately from DB backups):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Env vars

See `.env.example`. Required: `BOT_TOKEN`, `ADMIN_IDS`, `FERNET_KEY`.

| Variable | Default | Notes |
|----------|---------|-------|
| `GATE_ENABLED` | true | Join gate when channel id set; empty id + enabled → selfcheck red |
| `REQUIRED_CHANNEL_ID` | empty | Empty = gate off (unless GATE_ENABLED expects id) |
| `REQUIRED_CHANNEL_URL` | — | Join button URL |
| `TRUST_CHANNEL_ID` | = required | Proof/restock posts |
| `GATE_CACHE_SECONDS` | 120 | Membership cache |
| `RECEIPT_MAX_MB` | 10 | Sham receipt PDF/JPG/PNG max size |
| `MAX_QTY` | 50 | Per-order quantity cap |
| `REFERRAL_QUALIFY_MODE` | `first_purchase` | or `channel_join` |
| `REFERRAL_BURST_LIMIT` | 5 | Invitees/hour → one alert |
| `REFERRAL_MIN_ORDER_USD` | 2.00 | Min DELIVERED total to qualify |
| `CUSTOM_EMOJI_ENABLED` | false | Animated icons in DMs |
| `CUSTOM_EMOJI_IN_CHANNEL` | false | Allow custom emoji in channel posts |
| `AUTO_POST_PROOF` | true | Auto trust card on DELIVERED |
| `ORDER_ETA_TEXT` | AR ETA msg | Shown on low-balance hold |
| `ALLOW_SELL_WHEN_LOW_BALANCE` | true | Keep selling when StoreBat low |
| `ORDER_EXPIRY_MINUTES` | 45 | Unpaid only |
| `BACKUP_INTERVAL_HOURS` | 6 | SQLite backup API |

**Important:** the bot must be an **administrator** of `REQUIRED_CHANNEL_ID` and `TRUST_CHANNEL_ID` (can be the same channel).

## First-run checklist

1. Set `BOT_TOKEN`, `ADMIN_IDS`, `FERNET_KEY`
2. Add bot as admin to required/trust channel; set IDs + URL
3. `/admin` → sync StoreBat, payment settings
4. `/selfcheck` — REQUIRED_CHANNEL + TRUST green
5. `python scripts/live_smoke_test.py`
6. Test: join/leave gate, referral with 2 accounts, notify-me, Sham→proof, low-balance hold

## Backup / restore

- Automatic: `./data/backups/store_*.db`
- **FERNET_KEY is never in backups**

## Tests

```bash
pytest -q
python scripts/live_smoke_test.py
```

## Custom emoji icons

Animated (custom) emoji in bot messages need either a bot with additional Fragment
usernames **or** a bot owner with Telegram Premium, and only for messages the bot
sends directly to private/group/supergroup chats (not channel posts by default).

1. Set `CUSTOM_EMOJI_ENABLED=true` (keep `CUSTOM_EMOJI_IN_CHANNEL=false` unless you need proof cards).
2. Send a message containing a custom emoji to the bot, then `/emojiid` (or reply with `/emojiid`).
3. Bind: `/seticon shop <custom_emoji_id>` — keys listed by `/icons`.
4. On API errors the bot disables custom emoji automatically and falls back to unicode.

aiogram 3.15 already allows `icon_custom_emoji_id` / `style` via pydantic `extra=allow`
(no pin bump). Older clients show plain button text.

## Security notes

- Money = `Decimal`; timestamps UTC
- Fail closed; one admin alert per event
- Credentials Fernet-encrypted; proof cards never leak customer/credentials/supplier
