# Personality Insight AI — Telegram Bot

A Telegram bot that generates personalised **Laporan Potensi Diri** (personality insight reports) based on numerology and birth date. Reports are produced as branded PDFs using a Google Docs template.

---

## How It Works

1. User sends `/report` in Telegram
2. Bot asks for name, gender, date of birth, time of birth, and email
3. GPT-4o analyses the data using a custom knowledge base
4. The report is filled into a Google Docs template
5. The completed PDF is sent back to the user

Outside of report generation, the bot uses GPT-4o-mini for general conversation and to guide users.

---

## Stack

- **Telegram** — `python-telegram-bot`
- **AI** — OpenAI GPT-4o (report generation) + GPT-4o-mini (chat)
- **Pipeline** — LangChain Core (BaseTool + LCEL)
- **Template** — Google Docs API (fill placeholders) + Google Drive API (copy & export PDF)
- **Database** — Supabase (user records, report quota tracking)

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
| `GOOGLE_WORKING_FOLDER_ID` | Google Drive folder ID (shared with your Google account) |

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

This saves `google_token.json` — the bot uses this for all Drive/Docs operations.

### 4. Set up Supabase table

Run this SQL in your Supabase project:

```sql
create table personality_users (
  id bigint generated always as identity primary key,
  chat_id bigint unique not null,
  reports_generated int default 0,
  subscription_status text default 'free',
  created_at timestamptz default now()
);
```

### 5. Add knowledge base files

Place your numerology/personality knowledge files in the project root:

- `knowledge1.txt`
- `knowledge2.txt`

### 6. Run the bot

```bash
set -a && source .env && set +a
python3 bot.py
```

---

## Bot Commands

| Command | Description |
|---------|-------------|
| `/start` | Welcome message |
| `/report` | Generate a personality report |
| `/status` | Check remaining free reports |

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
