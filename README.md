# Personality Insight AI — Telegram Bot

A Telegram bot that generates personalised **Laporan Potensi Diri** (personality insight reports) based on numerology and birth date. Reports are produced as branded PDFs using a Google Docs template.

---

## How It Works

1. User sends `/report` in Telegram
2. Bot asks for name, gender, date of birth, time of birth, and email
3. GPT-4o analyses the data using a custom knowledge base
4. The report is filled into a Google Docs template
5. The completed PDF is sent back to the user

Outside of report generation, the bot uses GPT-4o-mini to assist users on topics related to reports, subscription, and FAQ.

---

## Stack

- **Telegram** — `python-telegram-bot`
- **AI** — OpenAI GPT-4o (report generation) + GPT-4o-mini (chat)
- **Pipeline** — LangChain Core (BaseTool + LCEL)
- **Template** — Google Docs API (fill placeholders) + Google Drive API (copy & export PDF)
- **Database** — Supabase (user records, subscription tracking)
- **Payments** — Stripe (subscription billing, webhooks)
- **Webhook server** — aiohttp (runs alongside Telegram polling)

---

## Subscription Model

### Plans

| Plan | Price | Reports |
|------|-------|---------|
| Free | — | 1 report (lifetime) |
| Subscribed | RM10/week | Unlimited |

### How Subscription Works

- User pays via Stripe Checkout (card stored, auto-charged weekly)
- Stripe auto-renews every week — no action needed from user
- If payment fails → subscription immediately cancelled, user notified
- User can cancel anytime via `/cancel` — access remains until end of current period
- User can reactivate a cancelled subscription via `/subscribe` before it expires (no charge, resumes auto-renew)

### Stripe Webhook Events Handled

| Event | Action |
|-------|--------|
| `checkout.session.completed` | Activate subscription for 7 days |
| `invoice.payment_succeeded` | Auto-renew: extend subscription by 7 days |
| `invoice.payment_failed` | Cancel subscription, set inactive, notify user |
| `customer.subscription.deleted` | Set user inactive (skipped if already renewed) |

---

## Setup

### 1. Clone and create virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install google-auth-oauthlib
```

### 2. Configure environment variables

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | OpenAI API key |
| `TELEGRAM_BOT_TOKEN` | Token from @BotFather |
| `SUPABASE_URL` | Your Supabase project URL |
| `SUPABASE_KEY` | Supabase anon key |
| `GOOGLE_WORKING_FOLDER_ID` | Google Drive folder ID for report copies |
| `STRIPE_SECRET_KEY` | Stripe secret key (`sk_live_...` or `sk_test_...`) |
| `STRIPE_PRICE_ID` | Stripe Price ID for the weekly plan (`price_...`) |
| `STRIPE_WEBHOOK_SECRET` | Stripe webhook signing secret (`whsec_...`) |
| `LOCAL_DEV` | Set `true` to skip webhook signature verification locally |

### 3. Set up Google OAuth2

1. Go to [Google Cloud Console](https://console.cloud.google.com)
2. Enable **Google Drive API** and **Google Docs API**
3. Create an **OAuth 2.0 Desktop** credential → download as `oauth_credentials.json`
4. Run the one-time auth script:

```bash
python3 - <<'EOF'
from google_auth_oauthlib.flow import InstalledAppFlow

flow = InstalledAppFlow.from_client_secrets_file("oauth_credentials.json", [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
])
creds = flow.run_local_server(port=0)
with open("google_token.json", "w") as f:
    f.write(creds.to_json())
print("Done!")
EOF
```

This saves `google_token.json` — the bot uses this for all Drive/Docs operations. Token auto-refreshes on expiry.

### 4. Set up Supabase table

Run this SQL in your Supabase project:

```sql
create table personality_users (
  id bigint generated always as identity primary key,
  chat_id bigint unique not null,
  reports_generated int default 0,
  subscription_status text default 'free',
  subscription_start timestamptz,
  subscription_end timestamptz,
  stripe_customer_id text,
  created_at timestamptz default now()
);
```

### 5. Set up Stripe

1. Create a product in Stripe Dashboard → **Products** → Add product
2. Set price: **RM10 / week** (recurring)
3. Copy the **Price ID** → set as `STRIPE_PRICE_ID` in `.env`
4. Go to **Settings → Billing → Subscriptions** → set retry to **Don't retry** (1 attempt only)

#### Stripe Webhook (Production)

1. Go to **Stripe Dashboard → Developers → Webhooks → Add endpoint**
2. Set URL: `https://yourdomain.com/stripe/webhook`
3. Select events:
   - `checkout.session.completed`
   - `invoice.payment_succeeded`
   - `invoice.payment_failed`
   - `customer.subscription.deleted`
4. Copy **Signing secret** → set as `STRIPE_WEBHOOK_SECRET` in `.env`
5. Set `LOCAL_DEV=false` in `.env`

#### Stripe Webhook (Local Testing)

Keep `LOCAL_DEV=true` in `.env` — this skips signature verification.

Simulate events manually:

```bash
# Simulate successful subscription
curl -X POST http://localhost:8080/stripe/webhook \
  -H "Content-Type: application/json" \
  -d '{"type":"checkout.session.completed","data":{"object":{"client_reference_id":"CHAT_ID","customer":"cus_xxx","subscription":"sub_xxx"}}}'

# Simulate auto-renew
curl -X POST http://localhost:8080/stripe/webhook \
  -H "Content-Type: application/json" \
  -d '{"type":"invoice.payment_succeeded","data":{"object":{"customer":"cus_xxx","billing_reason":"subscription_cycle"}}}'

# Simulate payment failure
curl -X POST http://localhost:8080/stripe/webhook \
  -H "Content-Type: application/json" \
  -d '{"type":"invoice.payment_failed","data":{"object":{"customer":"cus_xxx","subscription":"sub_xxx"}}}'

# Simulate cancel/expiry
curl -X POST http://localhost:8080/stripe/webhook \
  -H "Content-Type: application/json" \
  -d '{"type":"customer.subscription.deleted","data":{"object":{"customer":"cus_xxx"}}}'
```

Replace `CHAT_ID` with your Telegram chat ID and `cus_xxx`/`sub_xxx` with values from Supabase `stripe_customer_id` column.

### 6. Add knowledge base files

Place your numerology/personality knowledge files in the project root:

- `knowledge1.txt`
- `knowledge2.txt`

### 7. Run the bot

```bash
set -a && source .env && set +a
python3 bot.py
```

---

## Bot Commands

| Command | Description |
|---------|-------------|
| `/start` | Welcome message + main menu |
| `/menu` | Show main menu |
| `/report` | Generate a personality report |
| `/subscribe` | Subscribe at RM10/week |
| `/cancel` | Cancel subscription (access until period end) |
| `/status` | Check subscription status and next billing date |

---

## Subscription Flow

```
/subscribe
  └─ Active + not cancelled  → "Already active, auto-renews on X"
  └─ Active + cancelled      → Reactivate (no charge)
  └─ Inactive / expired      → Stripe Checkout page

Pay via Stripe
  └─ checkout.session.completed → Activate 7 days, notify user

Every week (auto)
  └─ invoice.payment_succeeded → Extend 7 days, notify user
  └─ invoice.payment_failed    → Cancel, set inactive, notify user

/cancel
  └─ Confirmation prompt → Yes → cancel_at_period_end=True
  └─ Period ends → customer.subscription.deleted → set inactive
```

---

## File Structure

```
personality_bot/
├── bot.py                  # Main bot
├── knowledge1.txt          # Knowledge base file 1
├── knowledge2.txt          # Knowledge base file 2
├── oauth_credentials.json  # Google OAuth2 client credentials
├── google_token.json       # Google OAuth2 token (auto-generated)
├── requirements.txt
├── .env
├── .env.example
└── Procfile                # For server deployment
```

---

## Production Deployment

When deploying to a server (Railway, Render, etc.):

1. Set all environment variables in the platform dashboard
2. Set `LOCAL_DEV=false`
3. Register your server URL as a Stripe webhook endpoint
4. Upload `google_token.json` as a secret file (or re-authenticate on server)
5. Bot runs on a single process — webhook server (port 8080) and Telegram polling run concurrently via asyncio
