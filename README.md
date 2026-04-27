# Personality Insight AI — Telegram Bot

A Telegram bot that generates personalised personality insight reports in Bahasa Melayu based on name, gender, and date of birth. Powered by GPT-4o with a custom knowledge base.

---

## How It Works

1. User sends `/report` in Telegram
2. Bot collects name, gender, date of birth (and optionally time of birth)
3. GPT-4o analyses the data and generates a structured personality profile
4. The report is sent as formatted messages directly in Telegram
5. Premium users can request deeper analysis: Kerjaya, Bisnes, or Relationship

---

## Stack

- **Telegram** — `python-telegram-bot`
- **AI** — OpenAI GPT-4o (report generation) + GPT-4o-mini (chat + data extraction)
- **Database** — Supabase (user records, subscription tracking, leads)
- **Payments** — Stripe (subscription billing, webhooks)
- **Webhook server** — aiohttp (runs alongside Telegram polling)

---

## Subscription Model

| Plan | Price | Features |
|------|-------|---------|
| Free | — | 1 report (lifetime) |
| Subscribed | RM10/week | Unlimited reports + extended analyses (Kerjaya, Bisnes, Relationship) + AI chat |

### How Subscription Works

- User pays via Stripe Checkout (card stored, auto-charged weekly)
- Stripe auto-renews every week
- If payment fails → subscription immediately cancelled, user notified
- User can cancel anytime via `/cancel` — access remains until end of current period
- User can reactivate a cancelled subscription via `/subscribe` before it expires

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
```

### 2. Configure environment variables

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | OpenAI API key |
| `TELEGRAM_BOT_TOKEN` | Token from @BotFather |
| `SUPABASE_URL` | Your Supabase project URL |
| `SUPABASE_KEY` | Supabase anon key |
| `STRIPE_SECRET_KEY` | Stripe secret key (`sk_live_...` or `sk_test_...`) |
| `STRIPE_PRICE_ID` | Stripe Price ID for the weekly plan (`price_...`) |
| `STRIPE_WEBHOOK_SECRET` | Stripe webhook signing secret (`whsec_...`) |
| `WEBHOOK_PORT` | Port for Stripe webhook server (default: `8080`) |
| `LOCAL_DEV` | Set `true` to skip webhook signature verification locally |

### 3. Set up Supabase tables

```sql
create table user_details (
  id bigint generated always as identity primary key,
  chat_id bigint unique not null,
  reports_generated int default 0,
  subscription_status text default 'free',
  subscription_start timestamptz,
  subscription_end timestamptz,
  stripe_customer_id text,
  created_at timestamptz default now()
);

create table report_details (
  id bigint generated always as identity primary key,
  chat_id bigint,
  name text,
  phone text,
  email text,
  gender text,
  birth_date text,
  birth_time text,
  raw_input text,
  created_at timestamptz default now()
);
```

### 4. Set up Stripe

1. Create a product in Stripe Dashboard → **Products** → Add product
2. Set price: **RM10 / week** (recurring)
3. Copy the **Price ID** → set as `STRIPE_PRICE_ID`
4. Go to **Settings → Billing → Subscriptions** → set retry to **Don't retry**

#### Stripe Webhook (Production)

1. Go to **Stripe Dashboard → Developers → Webhooks → Add endpoint**
2. Set URL: `https://yourdomain.com/stripe/webhook`
3. Select events: `checkout.session.completed`, `invoice.payment_succeeded`, `invoice.payment_failed`, `customer.subscription.deleted`
4. Copy **Signing secret** → set as `STRIPE_WEBHOOK_SECRET`

#### Local Testing

Set `LOCAL_DEV=true` to skip signature verification. Simulate events:

```bash
curl -X POST http://localhost:8080/stripe/webhook \
  -H "Content-Type: application/json" \
  -d '{"type":"checkout.session.completed","data":{"object":{"client_reference_id":"CHAT_ID","customer":"cus_xxx"}}}'
```

### 5. Add knowledge base files

Place your personality knowledge files in the project root:

- `knowledge1.txt` — writing style guide
- `knowledge2.txt` — format reference

### 6. Run the bot

```bash
set -a && source .env && set +a
python3 bot2.py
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
| `/status` | Check subscription status |

---

## File Structure

```
personality_bot/
├── bot2.py              # Main bot
├── knowledge1.txt       # Writing style guide
├── knowledge2.txt       # Format reference
├── requirements.txt
├── Procfile             # For server deployment
```

---

## Production Deployment

1. Set all environment variables in the platform dashboard
2. Set `LOCAL_DEV=false`
3. Register your server URL as a Stripe webhook endpoint
4. Bot runs on a single process — webhook server and Telegram polling run concurrently via asyncio
