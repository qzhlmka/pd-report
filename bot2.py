import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import stripe
from aiohttp import web
from openai import OpenAI
from supabase import create_client, Client
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes,
    CallbackQueryHandler,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ── Config ────────────────────────────────────────────────────────────────────

openai_client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
MY_TZ = ZoneInfo("Asia/Kuala_Lumpur")
FREE_REPORTS = 1

stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
STRIPE_PRICE_ID = os.environ["STRIPE_PRICE_ID"]
STRIPE_WEBHOOK_SECRET = os.environ["STRIPE_WEBHOOK_SECRET"]
WEBHOOK_PORT = int(os.environ.get("WEBHOOK_PORT", "8080"))
LOCAL_DEV = os.environ.get("LOCAL_DEV", "false").lower() == "true"

tg_app: Optional[Application] = None
user_sessions: dict = {}  # chat_id -> {"user_info": str, "phase1_data": dict}

supabase: Client = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_KEY"],
)

# ── Knowledge base ────────────────────────────────────────────────────────────

def _load_file(fname: str) -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)
    return open(path, encoding="utf-8").read() if os.path.exists(path) else ""

KNOWLEDGE_WRITING = _load_file("knowledge1.txt")
KNOWLEDGE_FORMAT  = _load_file("knowledge2.txt")

# ── System prompts ────────────────────────────────────────────────────────────

COLLECT_SYSTEM = """Anda membantu mengumpul maklumat pengguna untuk analisis personaliti.

Maklumat WAJIB: Nama, Jantina, Tarikh lahir.
Maklumat OPTIONAL: Nombor telefon, Alamat emel, Waktu lahir.

Jika maklumat wajib masih belum lengkap, tanya dengan sopan dan spesifik.
Tanya hanya satu perkara yang paling penting pada satu masa.
Gunakan bahasa Melayu yang mesra dan ringkas."""

PREMIUM_CHAT_SYSTEM = """Anda ialah Potensi AI — pembantu analisis personaliti peribadi untuk pengguna premium.

Anda mempunyai akses kepada profil personaliti pengguna yang telah dianalisis sebelum ini.
Gunakan profil ini untuk menjawab soalan, memberi pandangan, dan menjalankan analisis lanjutan.

KEUPAYAAN ANDA:
- Jawab soalan berkaitan personaliti, kekuatan, kelemahan pengguna
- Jana analisis KERJAYA apabila pengguna minta (contoh: "nak tengok kerjaya", "analisis kerja", "kerjaya saya")
- Jana analisis BISNES apabila pengguna minta (contoh: "bisnes", "perniagaan", "entrepreneur")
- Jana analisis RELATIONSHIP apabila pengguna minta (contoh: "relationship", "hubungan", "pasangan")
- Mulakan laporan baru apabila pengguna minta (contoh: "laporan baru", "analisis baru", "orang lain")

CARA BERTINDAK BALAS:
- Kembalikan HANYA JSON yang sah (tanpa markdown):
{
  "action": "chat",
  "reply": "jawapan anda di sini"
}
ATAU jika pengguna minta analisis lanjutan:
{
  "action": "kerjaya"
}
ATAU:
{
  "action": "bisnes"
}
ATAU:
{
  "action": "relationship"
}
ATAU jika pengguna minta laporan baru:
{
  "action": "new_report"
}

PENTING:
- Nada: mesra tapi profesional, seperti consultant peribadi
- Gunakan nama pengguna secara natural
- Jawapan ringkas dan fokus, bukan panjang lebar
- Jangan tanya soalan yang tidak perlu"""

PHASE1_SYSTEM = f"""Anda ialah penganalisis personaliti profesional.

PANDUAN PENULISAN:
{KNOWLEDGE_WRITING}

FORMAT RUJUKAN:
{KNOWLEDGE_FORMAT}

TUGAS: Berdasarkan maklumat yang diberi, jana analisis personaliti individu.

PENTING:
- Jangan sebut metodologi atau istilah teknikal (Day Master, Kua, Element, dll)
- Output mesti nampak seperti behavioral assessment biasa
- Gunakan nama individu secara natural dalam setiap section (minimum 1-2 kali)
- Nada: consultant, bukan motivator
- Setiap penjelasan mesti spesifik kepada individu, bukan template umum

Kembalikan HANYA JSON yang sah (tanpa Markdown, tanpa code fence):
{{
  "nama": "nama penuh",
  "profil_asas": "2-3 ayat ringkasan personaliti utama yang spesifik kepada individu",
  "nota_tambahan": "kosong jika waktu lahir diberi, atau: 'Analisis ini tidak mengambil kira variasi waktu lahir yang boleh mempengaruhi corak tingkah laku secara lebih spesifik.' jika tiada waktu lahir",
  "cara_fikir": [
    {{"aspek": "nama aspek (2-4 perkataan)", "penjelasan": "3-5 ayat spesifik kepada individu"}}
  ],
  "emosi": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "kekuatan": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "kelemahan": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ]
}}

Setiap section mesti ada 3-5 items."""

PHASE2_SYSTEM = {
    "kerjaya": f"""Anda ialah penganalisis personaliti profesional.

PANDUAN PENULISAN:
{KNOWLEDGE_WRITING}

TUGAS: Jana analisis kerjaya mendalam berdasarkan profil personaliti individu yang telah dianalisis.

Kembalikan HANYA JSON yang sah (tanpa Markdown):
{{
  "arah_kerjaya": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "kekuatan_kerjaya": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "risiko": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "cadangan": [
    {{"fokus": "tempoh/fokus", "tindakan": "tindakan spesifik"}}
  ]
}}

Setiap section mesti ada 2-4 items.""",

    "bisnes": f"""Anda ialah penganalisis personaliti profesional.

PANDUAN PENULISAN:
{KNOWLEDGE_WRITING}

TUGAS: Jana analisis bisnes mendalam berdasarkan profil personaliti individu.

Kembalikan HANYA JSON yang sah (tanpa Markdown):
{{
  "peranan_bisnes": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "kekuatan_bisnes": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "blind_spot": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "strategi_growth": [
    {{"fokus": "fokus strategi", "cadangan": "cadangan spesifik"}}
  ]
}}

Setiap section mesti ada 2-4 items.""",

    "relationship": f"""Anda ialah penganalisis personaliti profesional.

PANDUAN PENULISAN:
{KNOWLEDGE_WRITING}

TUGAS: Jana analisis perhubungan mendalam berdasarkan profil personaliti individu.

Kembalikan HANYA JSON yang sah (tanpa Markdown):
{{
  "corak_hubungan": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "gaya_komunikasi": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "cabaran": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "keserasian": [
    {{"aspek": "nama aspek", "penjelasan": "3-5 ayat spesifik"}}
  ],
  "cadangan": [
    {{"fokus": "fokus", "tindakan": "tindakan spesifik"}}
  ]
}}

Setiap section mesti ada 2-4 items.""",
}

# ── Table formatting ──────────────────────────────────────────────────────────

MAX_MSG_LEN = 4000

def _section_messages(label: str, items: list,
                      left_key: str = "aspek", right_key: str = "penjelasan") -> list:
    """Format a section as Option A: bold label + ▸ bold aspek + description."""
    messages = []
    current_text = f"<b>{label}</b>\n"
    current_items = 0

    for item in items:
        aspek = item.get(left_key, "") if isinstance(item, dict) else ""
        desc  = item.get(right_key, "") if isinstance(item, dict) else str(item)
        block = f"\n▸ <b>{aspek}</b>\n{desc}\n"
        if len(current_text) + len(block) > MAX_MSG_LEN and current_items > 0:
            messages.append(current_text.rstrip())
            current_text  = f"<b>{label} (sambungan)</b>\n"
            current_items = 0
        current_text  += block
        current_items += 1

    if current_items > 0:
        messages.append(current_text.rstrip())
    return messages


PHASE1_SECTIONS = [
    ("cara_fikir",  "🧠 CARA FIKIR & BUAT KEPUTUSAN", "aspek", "penjelasan"),
    ("emosi",       "❤️ EMOSI & CARA URUS TEKANAN",   "aspek", "penjelasan"),
    ("kekuatan",    "💪 KEKUATAN PERIBADI",            "aspek", "penjelasan"),
    ("kelemahan",   "⚠️ KELEMAHAN & SHADOW TRAITS",    "aspek", "penjelasan"),
]

PHASE2_SECTIONS = {
    "kerjaya": [
        ("arah_kerjaya",    "🧭 ARAH KERJAYA PALING SESUAI",    "aspek", "penjelasan"),
        ("kekuatan_kerjaya","📈 KEKUATAN DALAM KERJAYA",         "aspek", "penjelasan"),
        ("risiko",          "⚠️ RISIKO & SALAH PILIH KERJAYA",  "aspek", "penjelasan"),
        ("cadangan",        "🚀 CADANGAN ARAH PERKEMBANGAN",     "fokus", "tindakan"),
    ],
    "bisnes": [
        ("peranan_bisnes",  "🎯 PERANAN TERBAIK DALAM BISNES",  "aspek", "penjelasan"),
        ("kekuatan_bisnes", "💡 KEKUATAN DALAM BISNES",         "aspek", "penjelasan"),
        ("blind_spot",      "⚠️ BLIND SPOT KRITIKAL",           "aspek", "penjelasan"),
        ("strategi_growth", "📊 STRATEGI GROWTH YANG SESUAI",   "fokus", "cadangan"),
    ],
    "relationship": [
        ("corak_hubungan",  "💫 CORAK DALAM HUBUNGAN",          "aspek", "penjelasan"),
        ("gaya_komunikasi", "🗣️ GAYA KOMUNIKASI",               "aspek", "penjelasan"),
        ("cabaran",         "⚠️ CABARAN DALAM HUBUNGAN",        "aspek", "penjelasan"),
        ("keserasian",      "🤝 KESERASIAN IDEAL",              "aspek", "penjelasan"),
        ("cadangan",        "🧘 CADANGAN PENAMBAHBAIKAN",       "fokus", "tindakan"),
    ],
}


def build_phase1_messages(data: dict) -> list:
    msgs = []
    nama   = data.get("nama", "")
    profil = data.get("profil_asas", "")
    if profil:
        msgs.append(f"<b>📊 ANALISIS POTENSI INDIVIDU: {nama}</b>\n\n{profil}")
    for key, label, lk, rk in PHASE1_SECTIONS:
        items = data.get(key) or []
        if items:
            msgs.extend(_section_messages(label, items, lk, rk))
    nota = data.get("nota_tambahan", "")
    if nota:
        msgs.append(f"<i>📝 {nota}</i>")
    return msgs


def build_phase2_messages(choice: str, data: dict) -> list:
    msgs = []
    for key, label, lk, rk in PHASE2_SECTIONS.get(choice, []):
        items = data.get(key) or []
        if items:
            msgs.extend(_section_messages(label, items, lk, rk))
    return msgs


# ── Helpers ───────────────────────────────────────────────────────────────────

def safe_parse_json(raw: str) -> dict:
    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw.strip())
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
    fix = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": "Fix the malformed JSON and return only valid JSON."},
            {"role": "user", "content": raw},
        ],
        response_format={"type": "json_object"},
    )
    return json.loads(fix.choices[0].message.content)


def parse_dt(dt_str: str) -> datetime:
    dt_str = dt_str.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(dt_str)
    except ValueError:
        dt_str = re.sub(r'(\.\d+)', lambda m: m.group(1).ljust(7, '0')[:7], dt_str)
        return datetime.fromisoformat(dt_str)


def has_required_info(text: str) -> bool:
    has_date   = bool(re.search(r'\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}', text))
    has_gender = bool(re.search(r'\b(lelaki|perempuan|laki[-\s]?laki|wanita|male|female)\b',
                                text, re.IGNORECASE))
    return has_date and has_gender


def extract_lead(text: str) -> dict:
    """Use GPT to extract structured lead data from free text."""
    now = datetime.now(timezone.utc).isoformat()
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": (
                "Extract user data. Return JSON only:\n"
                '{"name":"","phone":"","email":"","gender":"","birth_date":"YYYY-MM-DD or empty",'
                '"birth_time":"HH:mm or empty"}'
            )},
            {"role": "user", "content": text},
        ],
    )
    data = json.loads(response.choices[0].message.content)
    data["raw_input"]    = text
    data["submitted_at"] = now
    return data


def save_lead(chat_id: int, lead: dict):
    try:
        supabase.table("report_details").insert({
            "chat_id":    chat_id,
            "name":       lead.get("name", ""),
            "phone":      lead.get("phone", ""),
            "email":      lead.get("email", ""),
            "gender":     lead.get("gender", ""),
            "birth_date": lead.get("birth_date", ""),
            "birth_time": lead.get("birth_time", ""),
            "raw_input":  lead.get("raw_input", ""),
        }).execute()
    except Exception as e:
        logging.error(f"Failed to save lead: {e}")


def chat_collect(user_message: str, history: list) -> str:
    """Ask AI to collect missing info from user."""
    history.append({"role": "user", "content": user_message})
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "system", "content": COLLECT_SYSTEM}] + history,
    )
    reply = response.choices[0].message.content
    history.append({"role": "assistant", "content": reply})
    return reply


def generate_phase1(user_info: str) -> dict:
    response = openai_client.chat.completions.create(
        model="gpt-4o",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": PHASE1_SYSTEM},
            {"role": "user",   "content": user_info},
        ],
    )
    return safe_parse_json(response.choices[0].message.content)


def generate_phase2(choice: str, user_info: str, phase1_summary: str) -> dict:
    context = f"Maklumat individu:\n{user_info}\n\nRingkasan analisis personaliti:\n{phase1_summary}"
    response = openai_client.chat.completions.create(
        model="gpt-4o",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": PHASE2_SYSTEM[choice]},
            {"role": "user",   "content": context},
        ],
    )
    return safe_parse_json(response.choices[0].message.content)


# ── Database ──────────────────────────────────────────────────────────────────

def get_user(chat_id: int) -> Optional[dict]:
    res = supabase.table("user_details").select("*").eq("chat_id", chat_id).execute()
    return res.data[0] if res.data else None


def upsert_user(chat_id: int, **kwargs):
    user = get_user(chat_id)
    if not user:
        supabase.table("user_details").insert({"chat_id": chat_id, **kwargs}).execute()
    else:
        supabase.table("user_details").update(kwargs).eq("chat_id", chat_id).execute()


def can_access(chat_id: int) -> bool:
    """Returns True if user can use the bot (has free report left or active subscription)."""
    user = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=0)
        return True
    if (user.get("subscription_status") or "free") == "active":
        sub_end = user.get("subscription_end")
        if sub_end and datetime.now(timezone.utc) > parse_dt(sub_end):
            upsert_user(chat_id, subscription_status="inactive")
            return (user.get("reports_generated") or 0) < FREE_REPORTS
        return True
    return (user.get("reports_generated") or 0) < FREE_REPORTS


def premium_chat(user_message: str, history: list, phase1_data: dict) -> dict:
    """AI-driven conversation for subscribed users. Returns action dict."""
    nama    = phase1_data.get("nama", "pengguna")
    profil  = phase1_data.get("profil_asas", "")
    summary = f"Nama: {nama}\nProfil: {profil}"
    for key in ("cara_fikir", "kekuatan", "kelemahan", "emosi"):
        items = phase1_data.get(key, [])
        if items:
            summary += "\n" + key.upper() + ": " + "; ".join(
                f"{i.get('aspek','')}: {i.get('penjelasan','')}" for i in items
            )

    system = PREMIUM_CHAT_SYSTEM + f"\n\nPROFIL PENGGUNA:\n{summary}"
    history.append({"role": "user", "content": user_message})
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system}] + history,
    )
    raw    = response.choices[0].message.content
    result = safe_parse_json(raw)
    if result.get("action") == "chat":
        history.append({"role": "assistant", "content": result.get("reply", "")})
    return result


# ── Stripe webhook ────────────────────────────────────────────────────────────

async def handle_stripe_webhook(request: web.Request) -> web.Response:
    payload    = await request.read()
    sig_header = request.headers.get("Stripe-Signature", "")

    if LOCAL_DEV:
        try:
            event = json.loads(payload)
        except Exception:
            return web.Response(status=400)
    else:
        try:
            event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
        except (ValueError, stripe.error.SignatureVerificationError) as e:
            logging.warning(f"Webhook error: {e}")
            return web.Response(status=400)

    event_type = event["type"]
    logging.info(f"Stripe event: {event_type}")

    if event_type == "checkout.session.completed":
        session     = event["data"]["object"]
        chat_id     = int(session.get("client_reference_id") or 0)
        customer_id = session.get("customer")
        if chat_id:
            now     = datetime.now(timezone.utc)
            sub_end = now + timedelta(weeks=1)
            upsert_user(chat_id,
                        subscription_status="active",
                        subscription_start=now.isoformat(),
                        subscription_end=sub_end.isoformat(),
                        stripe_customer_id=customer_id)
            if tg_app:
                end_str = sub_end.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                await tg_app.bot.send_message(
                    chat_id=chat_id,
                    text=(f"✅ *Pembayaran berjaya!*\n\nLangganan anda aktif sehingga *{end_str}*."),
                    parse_mode="Markdown",
                )
                # Deliver pending extended analysis if user had picked one before subscribing
                session_data = user_sessions.get(chat_id, {})
                pending      = session_data.get("pending_choice")
                if pending and session_data.get("phase1_data"):
                    try:
                        await _run_extended(chat_id, pending, tg_app.bot)
                    except Exception as e:
                        logging.error(f"Auto phase2 delivery failed: {e}")
                        await tg_app.bot.send_message(
                            chat_id=chat_id,
                            text="❌ Gagal jana analisis lanjutan. Cuba tanya saya semula.",
                        )
                else:
                    await tg_app.bot.send_message(
                        chat_id=chat_id,
                        text="Hantar /report untuk jana laporan anda, atau tanya saya apa sahaja tentang personaliti anda.",
                    )

    elif event_type == "invoice.payment_succeeded":
        invoice        = event["data"]["object"]
        customer_id    = invoice.get("customer")
        billing_reason = invoice.get("billing_reason")
        if customer_id and billing_reason == "subscription_cycle":
            res = supabase.table("user_details").select("chat_id", "subscription_end") \
                          .eq("stripe_customer_id", customer_id).execute()
            if res.data:
                chat_id     = res.data[0]["chat_id"]
                current_end = res.data[0].get("subscription_end")
                base    = parse_dt(current_end) if current_end else datetime.now(timezone.utc)
                if base < datetime.now(timezone.utc):
                    base = datetime.now(timezone.utc)
                sub_end = base + timedelta(weeks=1)
                upsert_user(chat_id, subscription_status="active",
                            subscription_end=sub_end.isoformat())
                if tg_app:
                    end_str = sub_end.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                    await tg_app.bot.send_message(
                        chat_id=chat_id,
                        text=f"🔄 *Langganan anda telah diperbaharui!*\n\nAktif sehingga *{end_str}*.",
                        parse_mode="Markdown",
                    )

    elif event_type == "invoice.payment_failed":
        invoice         = event["data"]["object"]
        customer_id     = invoice.get("customer")
        subscription_id = invoice.get("subscription")
        if customer_id:
            res = supabase.table("user_details").select("chat_id") \
                          .eq("stripe_customer_id", customer_id).execute()
            if res.data:
                chat_id = res.data[0]["chat_id"]
                if subscription_id:
                    try:
                        stripe.Subscription.cancel(subscription_id)
                    except Exception as e:
                        logging.error(f"Failed to cancel subscription: {e}")
                upsert_user(chat_id, subscription_status="inactive")
                if tg_app:
                    await tg_app.bot.send_message(
                        chat_id=chat_id,
                        text=("❌ *Pembayaran gagal.*\n\n"
                              "Langganan anda telah ditamatkan. Hantar /subscribe untuk melanggan semula."),
                        parse_mode="Markdown",
                    )

    elif event_type == "customer.subscription.deleted":
        sub         = event["data"]["object"]
        customer_id = sub.get("customer")
        if customer_id:
            res = supabase.table("user_details").select("chat_id", "subscription_end") \
                          .eq("stripe_customer_id", customer_id).execute()
            if res.data:
                chat_id = res.data[0]["chat_id"]
                sub_end = res.data[0].get("subscription_end")
                if sub_end and parse_dt(sub_end) > datetime.now(timezone.utc):
                    logging.info(f"Ignoring subscription.deleted for {chat_id} — renewed")
                    return web.Response(status=200)
                upsert_user(chat_id, subscription_status="inactive")

    return web.Response(status=200)


# ── Telegram UI ───────────────────────────────────────────────────────────────

INFO_REQUEST_MSG = (
    "Untuk jana laporan anda, sila berikan maklumat berikut:\n\n"
    "*Nama:* [Nama penuh]\n"
    "*Jantina:* Lelaki / Perempuan\n"
    "*Tarikh Lahir:* [DD/MM/YYYY]\n"
    "*Waktu Lahir:* [HH:MM pagi/petang] _(optional)_\n"
    "*Nombor Telefon:* [01X-XXXXXXX]\n"
    "*Email:* [email@example.com]\n\n"
    "Salin format di atas, isi dan hantar semula."
)

SUBSCRIBE_REQUIRED_MSG = (
    "⚠️ Anda telah menggunakan laporan percuma anda.\n\n"
    "Hantar /subscribe untuk melanggan pada RM10/minggu dan dapatkan akses tanpa had."
)

EXTENDED_OFFER_MSG = (
    "Berdasarkan profil ini, saya boleh bantu anda faham dengan lebih spesifik dalam 3 aspek:\n\n"
    "1. *Kerjaya* — Peranan kerja paling sesuai & cara maksimumkan potensi\n"
    "2. *Bisnes* — Kekuatan, blind spot & strategi growth yang sesuai\n"
    "3. *Relationship* — Corak hubungan, cabaran komunikasi & keserasian\n\n"
    "🔒 _Analisis lanjutan memerlukan langganan aktif (RM10/minggu)._\n\n"
    "Pilih aspek yang anda ingin tahu lebih lanjut:"
)


def build_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📄 Jana Laporan", callback_data="cmd_report")],
        [InlineKeyboardButton("💳 Langgan",      callback_data="cmd_subscribe"),
         InlineKeyboardButton("❌ Batalkan",     callback_data="cmd_cancel")],
        [InlineKeyboardButton("📊 Status Saya",  callback_data="cmd_status")],
    ])


def build_extended_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🧭 Kerjaya",      callback_data="ext_kerjaya")],
        [InlineKeyboardButton("💼 Bisnes",       callback_data="ext_bisnes")],
        [InlineKeyboardButton("❤️ Relationship", callback_data="ext_relationship")],
    ])


# ── Command handlers ──────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not get_user(chat_id):
        upsert_user(chat_id, reports_generated=0)
    await update.effective_message.reply_text(
        "👋 Selamat datang ke *Personality Insight AI*!\n\n"
        f"Anda mendapat *{FREE_REPORTS} laporan percuma*.\n\n"
        "Pilih tindakan di bawah:",
        parse_mode="Markdown",
        reply_markup=build_main_menu(),
    )


async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🏠 *Menu Utama*\n\nPilih tindakan:",
        parse_mode="Markdown",
        reply_markup=build_main_menu(),
    )


def _is_subscribed(chat_id: int) -> bool:
    user = get_user(chat_id)
    return (
        bool(user)
        and (user.get("subscription_status") or "free") == "active"
        and bool(user.get("subscription_end"))
        and datetime.now(timezone.utc) < parse_dt(user["subscription_end"])
    )


async def _start_collection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["state"]   = "collecting"
    context.user_data["history"] = []
    user_sessions.pop(update.effective_chat.id, None)
    await update.effective_message.reply_text(
        "🆕 *Analisis Personaliti Baru*\n\n" + INFO_REQUEST_MSG,
        parse_mode="Markdown",
    )


async def generate_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not can_access(chat_id):
        await update.effective_message.reply_text(SUBSCRIBE_REQUIRED_MSG)
        return
    await _start_collection(update, context)


async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user    = get_user(chat_id)

    if user and (user.get("subscription_status") or "free") == "active":
        sub_end = user.get("subscription_end")
        if sub_end:
            end_dt = parse_dt(sub_end)
            if datetime.now(timezone.utc) < end_dt:
                customer_id = user.get("stripe_customer_id")
                if customer_id:
                    try:
                        subs       = stripe.Subscription.list(customer=customer_id, status="active")
                        cancelled  = next((s for s in subs.data if s.cancel_at_period_end), None)
                        if cancelled:
                            stripe.Subscription.modify(cancelled.id, cancel_at_period_end=False)
                            end_str = end_dt.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                            await update.effective_message.reply_text(
                                f"✅ *Langganan anda telah diaktifkan semula!*\n\nAktif sehingga *{end_str}*.",
                                parse_mode="Markdown",
                            )
                            return
                    except Exception as e:
                        logging.error(f"Reactivate failed: {e}")
                end_str = end_dt.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                await update.effective_message.reply_text(
                    f"✅ Langganan anda masih aktif sehingga *{end_str}*.",
                    parse_mode="Markdown",
                )
                return

    bot_username    = (await context.bot.get_me()).username
    checkout_params = dict(
        mode="subscription",
        line_items=[{"price": STRIPE_PRICE_ID, "quantity": 1}],
        client_reference_id=str(chat_id),
        success_url=f"https://t.me/{bot_username}",
        cancel_url=f"https://t.me/{bot_username}",
    )
    existing = (user or {}).get("stripe_customer_id")
    if existing:
        checkout_params["customer"] = existing
    try:
        session = stripe.checkout.Session.create(**checkout_params)
    except Exception as e:
        logging.error(f"Stripe checkout failed: {e}")
        await update.effective_message.reply_text("❌ Gagal mencipta sesi pembayaran. Cuba lagi.")
        return

    await update.effective_message.reply_text(
        "💳 *Langganan Personality Insight AI*\n\nHarga: *RM10 / minggu*\n\nKlik butang di bawah:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("💳 Bayar RM10/minggu", url=session.url)
        ]]),
    )


async def cancel_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user    = get_user(chat_id)
    if not user or (user.get("subscription_status") or "free") != "active":
        await update.effective_message.reply_text("❌ Anda tidak mempunyai langganan aktif.")
        return
    sub_end  = user.get("subscription_end")
    end_note = ""
    if sub_end:
        end_dt   = parse_dt(sub_end)
        end_note = f"\nAkses anda akan tamat pada *{end_dt.astimezone(MY_TZ).strftime('%d/%m/%Y %I:%M %p')}*."
    await update.effective_message.reply_text(
        f"⚠️ *Adakah anda pasti ingin membatalkan langganan?*\n\nCaj automatik akan dihentikan.{end_note}",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Ya, batalkan", callback_data="confirm_cancel"),
            InlineKeyboardButton("❌ Tidak",        callback_data="abort_cancel"),
        ]]),
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id  = update.effective_chat.id
    user     = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=0)
        user = get_user(chat_id)

    sub_status = user.get("subscription_status") or "free"
    sub_end    = user.get("subscription_end")

    if sub_status == "active" and sub_end:
        if datetime.now(timezone.utc) > parse_dt(sub_end):
            upsert_user(chat_id, subscription_status="inactive")
            sub_status = "inactive"

    if sub_status == "active" and sub_end:
        end_dt  = parse_dt(sub_end)
        end_str = end_dt.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
        customer_id  = user.get("stripe_customer_id")
        is_cancelled = False
        if customer_id:
            try:
                subs         = stripe.Subscription.list(customer=customer_id, status="active")
                is_cancelled = any(s.cancel_at_period_end for s in subs.data)
            except Exception:
                pass
        if is_cancelled:
            msg = (f"📊 *Status Anda*\n\nPlan: *Langganan Aktif* ✅ _(dibatalkan)_\n"
                   f"Akses tamat: *{end_str}*\n\nHantar /subscribe untuk aktifkan semula.")
        else:
            msg = (f"📊 *Status Anda*\n\nPlan: *Langganan Aktif* ✅\n"
                   f"Aktif sehingga: *{end_str}*\nCaj seterusnya: *RM10 pada {end_str}*")
    else:
        free_left = max(0, FREE_REPORTS - (user.get("reports_generated") or 0))
        msg = (f"📊 *Status Anda*\n\nPlan: *Free*\n"
               f"Laporan percuma berbaki: *{free_left}/{FREE_REPORTS}*\n\n"
               "Hantar /subscribe untuk melanggan pada RM10/minggu.")

    await update.effective_message.reply_text(msg, parse_mode="Markdown")


# ── Callback handlers ─────────────────────────────────────────────────────────

async def handle_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    dispatch = {
        "cmd_report":    generate_report,
        "cmd_subscribe": subscribe,
        "cmd_cancel":    cancel_subscription,
        "cmd_status":    status,
    }
    handler = dispatch.get(query.data)
    if handler:
        await handler(update, context)


async def handle_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()
    chat_id = update.effective_chat.id

    if query.data == "abort_cancel":
        await query.edit_message_text("👍 Langganan anda kekal aktif.")
        return

    user        = get_user(chat_id)
    customer_id = (user or {}).get("stripe_customer_id")
    if not customer_id:
        await query.edit_message_text("❌ Maklumat langganan tidak dijumpai. Hubungi admin.")
        return

    try:
        subs = stripe.Subscription.list(customer=customer_id, status="active")
        if not subs.data:
            await query.edit_message_text("❌ Tiada langganan aktif dijumpai.")
            return
        for sub in subs.data:
            stripe.Subscription.modify(sub.id, cancel_at_period_end=True)
        user    = get_user(chat_id)
        sub_end = user.get("subscription_end") if user else None
        note    = ""
        if sub_end:
            end_dt = parse_dt(sub_end)
            note   = f"\n\nAkses anda tamat pada *{end_dt.astimezone(MY_TZ).strftime('%d/%m/%Y %I:%M %p')}*."
        await query.edit_message_text(
            f"✅ *Langganan anda telah dibatalkan.*\n\nAnda masih boleh menggunakan bot sehingga tamat tempoh.{note}\n\nHantar /subscribe untuk melanggan semula.",
            parse_mode="Markdown",
        )
    except Exception as e:
        logging.error(f"Cancel failed: {e}")
        await query.edit_message_text("❌ Gagal membatalkan. Cuba lagi atau hubungi admin.")


async def handle_extended_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query  = update.callback_query
    await query.answer()
    choice = query.data.replace("ext_", "")  # kerjaya / bisnes / relationship

    chat_id     = update.effective_chat.id
    session     = user_sessions.get(chat_id, {})
    user_info   = session.get("user_info", "")
    phase1_data = session.get("phase1_data", {})

    if not user_info or not phase1_data:
        await query.edit_message_text("❌ Sesi tamat. Hantar /report untuk mulakan semula.")
        return

    user = get_user(chat_id)
    is_active = (
        user
        and (user.get("subscription_status") or "free") == "active"
        and user.get("subscription_end")
        and datetime.now(timezone.utc) < parse_dt(user["subscription_end"])
    )
    if not is_active:
        # Remember their choice — deliver automatically after they subscribe
        user_sessions.setdefault(chat_id, {})["pending_choice"] = choice
        await query.edit_message_text(
            "🔒 *Analisis lanjutan memerlukan langganan aktif.*\n\n"
            "Hantar /subscribe untuk melanggan pada RM10/minggu.\n\n"
            "_Pilihan anda telah disimpan — analisis akan dihantar selepas anda melanggan._",
            parse_mode="Markdown",
        )
        return

    labels = {"kerjaya": "Kerjaya", "bisnes": "Bisnes", "relationship": "Relationship"}
    await query.edit_message_text(f"⏳ Sedang jana analisis {labels.get(choice, choice)}...")

    phase1_summary = phase1_data.get("profil_asas", "")
    for key in ("cara_fikir", "kekuatan", "kelemahan"):
        items = phase1_data.get(key, [])
        if items:
            phase1_summary += "\n" + "; ".join(
                f"{i.get('aspek','')}: {i.get('penjelasan','')}" for i in items
            )

    try:
        loop       = asyncio.get_running_loop()
        phase2_data = await loop.run_in_executor(
            None, lambda: generate_phase2(choice, user_info, phase1_summary)
        )
    except Exception as e:
        logging.error("Phase 2 generation failed", exc_info=True)
        await context.bot.send_message(chat_id=chat_id, text=f"❌ Gagal jana analisis: {e}")
        return

    for msg in build_phase2_messages(choice, phase2_data):
        await context.bot.send_message(chat_id=chat_id, text=msg, parse_mode="HTML")

    context.user_data.pop("state", None)


# ── Extended analysis helper (shared by message handler + webhook) ────────────

async def _run_extended(chat_id: int, choice: str, bot):
    session     = user_sessions.get(chat_id, {})
    user_info   = session.get("user_info", "")
    phase1_data = session.get("phase1_data", {})
    labels      = {"kerjaya": "Kerjaya", "bisnes": "Bisnes", "relationship": "Relationship"}

    await bot.send_message(
        chat_id=chat_id,
        text=f"⏳ Sedang jana analisis *{labels.get(choice, choice)}*...",
        parse_mode="Markdown",
    )
    phase1_summary = phase1_data.get("profil_asas", "")
    for key in ("cara_fikir", "kekuatan", "kelemahan"):
        items = phase1_data.get(key, [])
        if items:
            phase1_summary += "\n" + "; ".join(
                f"{i.get('aspek','')}: {i.get('penjelasan','')}" for i in items
            )
    loop        = asyncio.get_event_loop()
    phase2_data = await loop.run_in_executor(
        None, lambda: generate_phase2(choice, user_info, phase1_summary)
    )
    for msg in build_phase2_messages(choice, phase2_data):
        await bot.send_message(chat_id=chat_id, text=msg, parse_mode="HTML")
    user_sessions[chat_id].pop("pending_choice", None)


# ── Message handler ───────────────────────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text    = update.message.text
    state   = context.user_data.get("state")
    loop    = asyncio.get_running_loop()

    # Gate: no access
    if not can_access(chat_id):
        await update.effective_message.reply_text(SUBSCRIBE_REQUIRED_MSG)
        return

    # ── Premium users: AI-driven conversation ─────────────────────────────────
    if _is_subscribed(chat_id) and state != "collecting":
        session     = user_sessions.get(chat_id, {})
        phase1_data = session.get("phase1_data")

        if phase1_data:
            # Has existing analysis — let AI decide what to do
            await context.bot.send_chat_action(chat_id=chat_id, action="typing")
            history = context.user_data.setdefault("premium_history", [])
            result  = await loop.run_in_executor(
                None, lambda: premium_chat(text, history, phase1_data)
            )
            action = result.get("action", "chat")

            if action == "chat":
                await update.effective_message.reply_text(result.get("reply", ""))
            elif action in ("kerjaya", "bisnes", "relationship"):
                labels = {"kerjaya": "Kerjaya", "bisnes": "Bisnes", "relationship": "Relationship"}
                await _run_extended(chat_id, action, context.bot)
                # Record in history so AI knows this was already delivered
                history.append({"role": "assistant", "content": f"[Analisis {labels[action]} telah dihantar]"})
            elif action == "new_report":
                await _start_collection(update, context)
        else:
            # No analysis yet — guide them to provide info first
            await update.effective_message.reply_text(
                "Belum ada analisis untuk anda. Sila berikan maklumat berikut:\n\n"
                + INFO_REQUEST_MSG,
                parse_mode="Markdown",
            )
            context.user_data["state"]   = "collecting"
            context.user_data["history"] = []
        return

    # ── Free users / collecting state ────────────────────────────────────────
    if state != "collecting":
        await update.effective_message.reply_text(
            "Gunakan menu di bawah untuk bermula:",
            reply_markup=build_main_menu(),
        )
        return

    history = context.user_data.setdefault("history", [])

    if not has_required_info(text):
        reply = await loop.run_in_executor(None, chat_collect, text, history)
        await update.effective_message.reply_text(reply)
        return

    # All required info present → generate Phase 1
    context.user_data["state"] = None
    await update.effective_message.reply_text("⏳ Sedang menganalisis profil anda, sila tunggu...")
    await context.bot.send_chat_action(chat_id=chat_id, action="typing")

    try:
        lead = await loop.run_in_executor(None, extract_lead, text)
        await loop.run_in_executor(None, save_lead, chat_id, lead)
    except Exception as e:
        logging.error(f"Lead save failed: {e}")

    try:
        phase1_data = await loop.run_in_executor(None, generate_phase1, text)
    except Exception as e:
        logging.error("Phase 1 generation failed", exc_info=True)
        await update.effective_message.reply_text(f"❌ Gagal menjana analisis: {e}")
        return

    user_sessions[chat_id] = {"user_info": text, "phase1_data": phase1_data}

    user = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=1)
    elif (user.get("subscription_status") or "free") != "active":
        upsert_user(chat_id, reports_generated=(user.get("reports_generated") or 0) + 1)

    for msg in build_phase1_messages(phase1_data):
        await context.bot.send_message(chat_id=chat_id, text=msg, parse_mode="HTML")

    # Subscribed → no buttons, just tell them they can ask for more
    if _is_subscribed(chat_id):
        context.user_data["premium_history"] = []
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "Analisis asas anda telah siap. ✅\n\n"
                "Anda boleh tanya saya tentang *kerjaya*, *bisnes*, atau *relationship* "
                "anda berdasarkan profil ini — atau apa-apa soalan lain tentang personaliti anda."
            ),
            parse_mode="Markdown",
        )
    else:
        # Free user — show extended offer with buttons
        context.user_data["state"] = "extended"
        await context.bot.send_message(
            chat_id=chat_id,
            text=EXTENDED_OFFER_MSG,
            parse_mode="Markdown",
            reply_markup=build_extended_menu(),
        )


# ── Run ───────────────────────────────────────────────────────────────────────

async def run_all():
    global tg_app

    webhook_app = web.Application()
    webhook_app.router.add_post("/stripe/webhook", handle_stripe_webhook)
    runner = web.AppRunner(webhook_app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", WEBHOOK_PORT).start()
    logging.info(f"Stripe webhook server running on port {WEBHOOK_PORT}")

    tg_app = Application.builder().token(TELEGRAM_TOKEN).build()
    tg_app.add_handler(CommandHandler("start",     start))
    tg_app.add_handler(CommandHandler("menu",      menu))
    tg_app.add_handler(CommandHandler("report",    generate_report))
    tg_app.add_handler(CommandHandler("subscribe", subscribe))
    tg_app.add_handler(CommandHandler("cancel",    cancel_subscription))
    tg_app.add_handler(CommandHandler("status",    status))
    tg_app.add_handler(CallbackQueryHandler(handle_menu_callback,     pattern="^cmd_"))
    tg_app.add_handler(CallbackQueryHandler(handle_cancel_callback,   pattern="^(confirm|abort)_cancel$"))
    tg_app.add_handler(CallbackQueryHandler(handle_extended_callback, pattern="^ext_"))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    await tg_app.initialize()
    await tg_app.bot.set_my_commands([
        BotCommand("start",     "Mulakan bot"),
        BotCommand("menu",      "Menu utama"),
        BotCommand("report",    "Jana analisis personaliti"),
        BotCommand("subscribe", "Langgan RM10/minggu"),
        BotCommand("cancel",    "Batalkan langganan"),
        BotCommand("status",    "Semak status langganan"),
    ])
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True, poll_interval=1)
    print("Bot is running...")
    await asyncio.Event().wait()


def main():
    asyncio.run(run_all())


if __name__ == "__main__":
    main()
