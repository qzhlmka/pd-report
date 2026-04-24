import asyncio
import io
import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from typing import Optional, Type
from zoneinfo import ZoneInfo

import stripe
from aiohttp import web
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import BaseTool
from openai import OpenAI
from pydantic import BaseModel, Field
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
TEMPLATE_DOC_ID = "1gVO-U4bj7zMzczqpb8_KV8SXj-tzrVPILTfhgF19aiU"
TOKEN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_token.json")
WORKING_FOLDER_ID = os.environ.get("GOOGLE_WORKING_FOLDER_ID", "")
MY_TZ = ZoneInfo("Asia/Kuala_Lumpur")
FREE_REPORTS = 1
CHAT_HISTORY_LIMIT = 20

stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
STRIPE_PRICE_ID = os.environ["STRIPE_PRICE_ID"]
STRIPE_WEBHOOK_SECRET = os.environ["STRIPE_WEBHOOK_SECRET"]
WEBHOOK_PORT = int(os.environ.get("WEBHOOK_PORT", "8080"))

chat_histories: dict[int, list[dict]] = {}
tg_app: Optional[Application] = None

supabase: Client = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_KEY"],
)

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
]

CHAT_SYSTEM_PROMPT = """Anda adalah Potensi AI — pembantu rasmi untuk bot Personality Insight AI.

Anda HANYA boleh membantu dalam tiga topik berikut:

1. LAPORAN POTENSI DIRI
   - Terangkan apa itu laporan potensi diri dan manfaatnya
   - Bantu pengguna memahami cara menjana laporan
   - Arahkan pengguna untuk guna /report untuk menjana laporan
   - Jangan buat analisis atau laporan terus dalam chat

2. LANGGANAN
   - Terangkan pelan langganan: RM10/minggu
   - Arahkan pengguna ke /subscribe untuk melanggan
   - Arahkan pengguna ke /cancel untuk batalkan langganan
   - Arahkan pengguna ke /status untuk semak status langganan

3. SOALAN LAZIM (FAQ)
   - Soalan tentang cara guna bot
   - Soalan tentang pembayaran dan Stripe
   - Soalan tentang laporan yang dihasilkan
   - Soalan tentang data dan privasi pengguna

PENTING — Had yang mesti dipatuhi:
- Jika pengguna bertanya tentang topik lain (politik, sukan, memasak, berita, dll), tolak dengan sopan dan beritahu bahawa anda hanya boleh membantu tentang laporan potensi diri, langganan, dan FAQ bot ini.
- Jangan sekali-kali menjawab soalan di luar tiga topik di atas.
- Jawapan hendaklah ringkas (2-4 ayat) melainkan pengguna meminta penjelasan lanjut.
- Gunakan bahasa Melayu yang mesra dan profesional."""

# ── Load knowledge base at startup ───────────────────────────────────────────

def _load_knowledge() -> str:
    base = os.path.dirname(os.path.abspath(__file__))
    parts = []
    for fname in ("knowledge1.txt", "knowledge2.txt"):
        path = os.path.join(base, fname)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                parts.append(f"=== {fname} ===\n{f.read()}")
    return "\n\n".join(parts)

KNOWLEDGE_BASE = _load_knowledge()

SYSTEM_PROMPT = f"""Anda adalah pakar analisis potensi diri berdasarkan numerologi dan tarikh lahir.
Gunakan ilmu pengetahuan berikut sebagai rujukan utama anda:

{KNOWLEDGE_BASE}

Tugas anda: berdasarkan maklumat pengguna, jana laporan potensi diri yang LENGKAP, MENDALAM dan TERPERINCI dalam bahasa Melayu.

PENTING — Panduan penulisan:
- Setiap "description" MESTI mengandungi MINIMUM 4-6 ayat yang panjang dan bermakna.
- Setiap ayat perlu menjelaskan MENGAPA, BAGAIMANA, dan APA implikasi praktikalnya kepada pengguna.
- Gunakan contoh nyata, situasi kehidupan sebenar, dan nasihat yang boleh diambil tindakan.
- Jangan tulis ayat yang ringkas atau umum. Setiap penerangan mesti spesifik kepada pengguna berdasarkan nombor dan tarikh lahirnya.
- Untuk "halangan", setiap item mesti sekurang-kurangnya 4-5 ayat penuh yang menjelaskan halangan tersebut secara mendalam beserta cara mengatasinya.

Kembalikan HANYA JSON yang sah, tanpa Markdown, tanpa code fence.

Format JSON yang diperlukan:
{{
  "nama": "nama penuh pengguna",
  "jantina": "jantina pengguna",
  "tarikhLahir": "tarikh lahir",
  "waktuLahir": "waktu lahir (kosong jika tiada)",
  "email": "emel (kosong jika tiada)",
  "kekuatan": [
    {{"title": "Tajuk Kekuatan", "description": "Minimum 4-6 ayat panjang. Terangkan kekuatan ini secara mendalam — bagaimana ia terbentuk dari nombor lahir, bagaimana ia dizahirkan dalam kehidupan harian, contoh situasi di mana ia memberi kelebihan, dan nasihat untuk memaksimumkan kekuatan ini."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}}
  ],
  "kelemahan": [
    {{"title": "Tajuk Kelemahan", "description": "Minimum 4-6 ayat panjang. Terangkan kelemahan ini secara jujur — punca dari numerologi, bagaimana ia mempengaruhi hubungan dan kerjaya, tanda-tanda amaran, dan langkah konkrit untuk mengatasinya."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}}
  ],
  "kerjaya": [
    {{"title": "Bidang Kerjaya", "description": "Minimum 4-5 ayat panjang. Jelaskan mengapa bidang ini sesuai berdasarkan nombor lahir, peranan spesifik yang paling sesuai, persekitaran kerja yang ideal, dan potensi kejayaan jangka panjang."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}}
  ],
  "bisnes": [
    {{"title": "Bidang Bisnes", "description": "Minimum 4-5 ayat panjang. Terangkan jenis bisnes yang paling sesuai, mengapa ia sejajar dengan personaliti dan nombor lahir, strategi perniagaan yang berkesan, dan peluang unik yang boleh dimanfaatkan."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}}
  ],
  "kekayaan": [
    {{"title": "Aspek Kewangan", "description": "Minimum 4-5 ayat panjang. Huraikan potensi kewangan berdasarkan nombor lahir, cara terbaik menjana kekayaan, tabiat kewangan semula jadi, dan strategi pelaburan yang sesuai."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}}
  ],
  "faktor": [
    {{"title": "Faktor Kejayaan", "description": "Minimum 4-5 ayat panjang. Jelaskan faktor dalaman atau luaran yang mempengaruhi kejayaan kewangan, bagaimana nombor lahir menentukan corak ini, dan tindakan yang perlu diambil untuk memanfaatkannya."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}},
    {{"title": "...", "description": "..."}}
  ],
  "halangan": [
    "Minimum 4-5 ayat penuh. Huraikan halangan pertama secara mendalam — apakah ia, mengapa ia wujud berdasarkan nombor lahir, bagaimana ia biasanya dizahirkan dalam kehidupan, dan langkah-langkah praktikal yang boleh diambil untuk mengatasi atau mengurangkan kesannya.",
    "Huraian mendalam halangan kedua dengan format yang sama.",
    "Huraian mendalam halangan ketiga.",
    "Huraian mendalam halangan keempat.",
    "Huraian mendalam halangan kelima."
  ]
}}"""


# ── Database ──────────────────────────────────────────────────────────────────

def get_user(chat_id: int) -> Optional[dict]:
    res = supabase.table("personality_users").select("*").eq("chat_id", chat_id).execute()
    return res.data[0] if res.data else None


def upsert_user(chat_id: int, **kwargs):
    user = get_user(chat_id)
    if not user:
        supabase.table("personality_users").insert({"chat_id": chat_id, **kwargs}).execute()
    else:
        supabase.table("personality_users").update(kwargs).eq("chat_id", chat_id).execute()


def can_generate(chat_id: int) -> bool:
    user = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=0)
        return True

    if (user.get("subscription_status") or "free") == "active":
        sub_end = user.get("subscription_end")
        if sub_end:
            end_dt = parse_dt(sub_end)
            if datetime.now(timezone.utc) > end_dt:
                upsert_user(chat_id, subscription_status="inactive")
                return (user.get("reports_generated") or 0) < FREE_REPORTS
        return True

    return (user.get("reports_generated") or 0) < FREE_REPORTS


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


def _fmt_bold_list(items: list) -> str:
    parts = []
    for i, item in enumerate(items, 1):
        if isinstance(item, dict):
            parts.append(f"{i}. {item.get('title', '')}\n{item.get('description', '')}")
        else:
            parts.append(f"{i}. {item}")
    return "\n\n".join(parts)


def _fmt_colon_list(items: list) -> str:
    parts = []
    for i, item in enumerate(items, 1):
        if isinstance(item, dict):
            parts.append(f"{i}. {item.get('title', '')}: {item.get('description', '')}")
        else:
            parts.append(f"{i}. {item}")
    return "\n\n".join(parts)


def _fmt_numbered(items: list) -> str:
    parts = []
    for i, item in enumerate(items, 1):
        text = item.get("description", str(item)) if isinstance(item, dict) else str(item)
        parts.append(f"{i}. {text}")
    return "\n\n".join(parts)


def data_to_replacements(data: dict) -> dict:
    r = {}
    for key in ("nama", "jantina", "tarikhLahir", "waktuLahir", "email"):
        r[key] = str(data.get(key) or "")
    for key in ("kekuatan", "kelemahan"):
        r[key] = _fmt_bold_list(data.get(key) or [])
    for key in ("kerjaya", "bisnes", "kekayaan", "faktor"):
        r[key] = _fmt_colon_list(data.get(key) or [])
    r["halangan"] = _fmt_numbered(data.get("halangan") or [])
    return r


def parse_dt(dt_str: str) -> datetime:
    dt_str = dt_str.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(dt_str)
    except ValueError:
        dt_str = re.sub(r'(\.\d+)', lambda m: m.group(1).ljust(7, '0')[:7], dt_str)
        return datetime.fromisoformat(dt_str)


def _wrap_text(text: str, width: int) -> list:
    words = text.split()
    lines = []
    current = ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = (current + " " + word).strip()
    if current:
        lines.append(current)
    return lines or [""]


def _build_section_table(items: list, aspek_w: int = 13, penjelasan_w: int = 26) -> str:
    top    = f"┌{'─' * (aspek_w + 2)}┬{'─' * (penjelasan_w + 2)}┐"
    header = f"│ {'Aspek':<{aspek_w}} │ {'Penjelasan':<{penjelasan_w}} │"
    mid    = f"├{'─' * (aspek_w + 2)}┼{'─' * (penjelasan_w + 2)}┤"
    sep    = f"├{'─' * (aspek_w + 2)}┼{'─' * (penjelasan_w + 2)}┤"
    bot    = f"└{'─' * (aspek_w + 2)}┴{'─' * (penjelasan_w + 2)}┘"

    rows = [top, header, mid]
    for i, item in enumerate(items):
        if isinstance(item, dict):
            aspek = item.get("title", "")
            penjelasan = item.get("description", "")
        else:
            aspek = f"#{i + 1}"
            penjelasan = str(item)

        aspek_lines = _wrap_text(aspek, aspek_w)
        p_lines = _wrap_text(penjelasan, penjelasan_w)
        n = max(len(aspek_lines), len(p_lines))
        aspek_lines += [""] * (n - len(aspek_lines))
        p_lines += [""] * (n - len(p_lines))

        for j in range(n):
            rows.append(f"│ {aspek_lines[j]:<{aspek_w}} │ {p_lines[j]:<{penjelasan_w}} │")

        if i < len(items) - 1:
            rows.append(sep)

    rows.append(bot)
    return "\n".join(rows)


SECTION_LABELS = {
    "kekuatan": "KEKUATAN",
    "kelemahan": "KELEMAHAN",
    "kerjaya": "KERJAYA",
    "bisnes": "BISNES",
    "kekayaan": "KEKAYAAN",
    "faktor": "FAKTOR KEJAYAAN",
    "halangan": "HALANGAN",
}


def format_report_for_chat(data: dict) -> list:
    """Return list of (section_title, pre_formatted_text) for each section."""
    sections = []
    for key, label in SECTION_LABELS.items():
        items = data.get(key) or []
        if not items:
            continue
        table = _build_section_table(items)
        sections.append((label, f"<pre>{table}</pre>"))
    return sections


def run_report_pipeline(user_info: str) -> tuple:
    """Run full report pipeline, returning (pdf_buf, data_dict)."""
    json_str = assistant_tool.invoke({"user_info": user_info})
    data = json.loads(json_str)
    doc_id = fill_tool.invoke({"report_json": json_str})
    pdf_buf = export_tool.invoke({"doc_id": doc_id})
    return pdf_buf, data


def get_google_creds() -> Credentials:
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, GOOGLE_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_PATH, "w") as f:
            f.write(creds.to_json())
    return creds


def chat_with_user(chat_id: int, user_message: str) -> str:
    history = chat_histories.setdefault(chat_id, [])
    history.append({"role": "user", "content": user_message})
    if len(history) > CHAT_HISTORY_LIMIT:
        history[:] = history[-CHAT_HISTORY_LIMIT:]
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "system", "content": CHAT_SYSTEM_PROMPT}] + history,
    )
    reply = response.choices[0].message.content
    history.append({"role": "assistant", "content": reply})
    return reply


# ── Tool Input Schemas ────────────────────────────────────────────────────────

class GenerateReportInput(BaseModel):
    user_info: str = Field(description="User's personal information (name, DOB, gender, etc)")


class FillTemplateInput(BaseModel):
    report_json: str = Field(description="JSON string of the structured report data")


class ExportPDFInput(BaseModel):
    doc_id: str = Field(description="Google Doc ID of the filled report to export as PDF")


# ── Tool 1: Generate report via chat.completions + knowledge base ─────────────

class PersonalityAssistantTool(BaseTool):
    name: str = "personality_assistant"
    description: str = (
        "Generates a structured personality report in JSON format using the "
        "knowledge base and the user's personal info."
    )
    args_schema: Type[BaseModel] = GenerateReportInput

    def _run(self, user_info: str) -> str:
        response = openai_client.chat.completions.create(
            model="gpt-4o",
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_info},
            ],
        )
        raw = response.choices[0].message.content
        data = safe_parse_json(raw)
        logging.info(f"Report generated for: {data.get('nama')}")
        return json.dumps(data, ensure_ascii=False)

    async def _arun(self, **kwargs):
        raise NotImplementedError("Use sync version")


# ── Tool 2: Fill Google Doc template ─────────────────────────────────────────

class FillTemplateTool(BaseTool):
    name: str = "fill_report_template"
    description: str = (
        "Copies the Google Doc template from Drive, replaces all {{placeholders}} "
        "with the generated report content, and returns the new doc ID."
    )
    args_schema: Type[BaseModel] = FillTemplateInput

    def _run(self, report_json: str) -> str:
        data = json.loads(report_json)
        creds = get_google_creds()
        drive = build("drive", "v3", credentials=creds)
        docs = build("docs", "v1", credentials=creds)

        body = {"name": f"Laporan Potensi Diri - {data.get('nama', 'User')}"}
        if WORKING_FOLDER_ID:
            body["parents"] = [WORKING_FOLDER_ID]
        copy = drive.files().copy(
            fileId=TEMPLATE_DOC_ID,
            body=body,
            supportsAllDrives=True,
        ).execute()
        doc_id = copy["id"]

        replacements = data_to_replacements(data)
        requests = [
            {
                "replaceAllText": {
                    "containsText": {"text": f"{{{{{key}}}}}", "matchCase": True},
                    "replaceText": value,
                }
            }
            for key, value in replacements.items()
            if value
        ]
        docs.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests},
        ).execute()

        logging.info(f"Template filled, doc_id: {doc_id}")
        return doc_id

    async def _arun(self, **kwargs):
        raise NotImplementedError("Use sync version")


# ── Tool 3: Export as PDF ─────────────────────────────────────────────────────

class ExportPDFTool(BaseTool):
    name: str = "export_report_pdf"
    description: str = (
        "Exports the filled Google Doc as a PDF, then deletes the temporary copy. "
        "Returns the PDF as a BytesIO object."
    )
    args_schema: Type[BaseModel] = ExportPDFInput

    def _run(self, doc_id: str) -> io.BytesIO:
        creds = get_google_creds()
        drive = build("drive", "v3", credentials=creds)

        pdf_bytes = drive.files().export(
            fileId=doc_id, mimeType="application/pdf",
        ).execute()
        drive.files().delete(fileId=doc_id, supportsAllDrives=True).execute()

        buf = io.BytesIO(pdf_bytes)
        buf.seek(0)
        logging.info("PDF exported and temp doc deleted")
        return buf

    async def _arun(self, **kwargs):
        raise NotImplementedError("Use sync version")


# ── LangChain pipeline ────────────────────────────────────────────────────────

assistant_tool = PersonalityAssistantTool()
fill_tool = FillTemplateTool()
export_tool = ExportPDFTool()

report_pipeline = (
    assistant_tool
    | RunnableLambda(lambda report_json: fill_tool.invoke({"report_json": report_json}))
    | RunnableLambda(lambda doc_id: export_tool.invoke({"doc_id": doc_id}))
)


# ── Stripe webhook handler ────────────────────────────────────────────────────

LOCAL_DEV = os.environ.get("LOCAL_DEV", "false").lower() == "true"

async def handle_stripe_webhook(request: web.Request) -> web.Response:
    payload = await request.read()
    sig_header = request.headers.get("Stripe-Signature", "")

    if LOCAL_DEV:
        try:
            event = json.loads(payload)
            logging.info(f"Stripe event (no sig check): {event.get('type')}")
        except Exception as e:
            logging.warning(f"Failed to parse webhook payload: {e}")
            return web.Response(status=400)
    else:
        try:
            event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
        except ValueError as e:
            logging.warning(f"Webhook ValueError: {e}")
            return web.Response(status=400)
        except stripe.error.SignatureVerificationError as e:
            logging.warning(f"Webhook signature error: {e}")
            return web.Response(status=400)

    event_type = event["type"]
    logging.info(f"Stripe event: {event_type}")

    if event_type == "checkout.session.completed":
        session = event["data"]["object"]
        chat_id = int(session.get("client_reference_id") or 0)
        customer_id = session.get("customer")
        if chat_id:
            now = datetime.now(timezone.utc)
            sub_end = now + timedelta(weeks=1)
            upsert_user(
                chat_id,
                subscription_status="active",
                subscription_start=now.isoformat(),
                subscription_end=sub_end.isoformat(),
                stripe_customer_id=customer_id,
            )
            if tg_app:
                end_str = sub_end.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                await tg_app.bot.send_message(
                    chat_id=chat_id,
                    text=(
                        "✅ *Pembayaran berjaya!*\n\n"
                        f"Langganan anda aktif sehingga *{end_str}*.\n\n"
                        "Hantar /report untuk menjana laporan anda sekarang."
                    ),
                    parse_mode="Markdown",
                )

    elif event_type == "invoice.payment_succeeded":
        invoice = event["data"]["object"]
        customer_id = invoice.get("customer")
        billing_reason = invoice.get("billing_reason")
        if customer_id and billing_reason == "subscription_cycle":
            res = supabase.table("personality_users").select("chat_id", "subscription_end").eq(
                "stripe_customer_id", customer_id
            ).execute()
            if res.data:
                chat_id = res.data[0]["chat_id"]
                current_end = res.data[0].get("subscription_end")
                if current_end:
                    base = parse_dt(current_end)
                    if base < datetime.now(timezone.utc):
                        base = datetime.now(timezone.utc)
                else:
                    base = datetime.now(timezone.utc)
                sub_end = base + timedelta(weeks=1)
                upsert_user(
                    chat_id,
                    subscription_status="active",
                    subscription_end=sub_end.isoformat(),
                )
                if tg_app:
                    end_str = sub_end.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                    await tg_app.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            "🔄 *Langganan anda telah diperbaharui!*\n\n"
                            f"Aktif sehingga *{end_str}*."
                        ),
                        parse_mode="Markdown",
                    )

    elif event_type == "invoice.payment_failed":
        invoice = event["data"]["object"]
        customer_id = invoice.get("customer")
        subscription_id = invoice.get("subscription")
        if customer_id:
            res = supabase.table("personality_users").select("chat_id").eq(
                "stripe_customer_id", customer_id
            ).execute()
            if res.data:
                chat_id = res.data[0]["chat_id"]
                # Cancel subscription immediately — no retry
                if subscription_id:
                    try:
                        stripe.Subscription.cancel(subscription_id)
                    except Exception as e:
                        logging.error(f"Failed to cancel subscription after payment failure: {e}")
                upsert_user(chat_id, subscription_status="inactive")
                logging.info(f"Subscription deactivated after payment failure for chat_id: {chat_id}")
                if tg_app:
                    await tg_app.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            "❌ *Pembayaran gagal.*\n\n"
                            "Langganan anda telah ditamatkan. Sila hantar /subscribe untuk melanggan semula."
                        ),
                        parse_mode="Markdown",
                    )

    elif event_type == "customer.subscription.deleted":
        sub = event["data"]["object"]
        customer_id = sub.get("customer")
        if customer_id:
            res = supabase.table("personality_users").select("chat_id", "subscription_end").eq(
                "stripe_customer_id", customer_id
            ).execute()
            if res.data:
                chat_id = res.data[0]["chat_id"]
                sub_end = res.data[0].get("subscription_end")
                if sub_end:
                    end_dt = parse_dt(sub_end)
                    if end_dt > datetime.now(timezone.utc):
                        # User renewed — subscription_end is still in future, don't deactivate
                        logging.info(f"Ignoring subscription.deleted for chat_id {chat_id} — renewed until {sub_end}")
                        return web.Response(status=200)
                upsert_user(chat_id, subscription_status="inactive")
                logging.info(f"Subscription cancelled for chat_id: {chat_id}")

    return web.Response(status=200)


# ── Telegram handlers ─────────────────────────────────────────────────────────

INFO_REQUEST_MSG = (
    "Untuk menjana laporan anda, sila berikan maklumat berikut:\n\n"
    "*Nama:* [Nama penuh]\n"
    "*Jantina:* Lelaki / Perempuan\n"
    "*Tarikh Lahir:* [DD/MM/YYYY]\n"
    "*Waktu Lahir:* [HH:MM pagi/petang]\n"
    "*Email:* [email@example.com]\n\n"
    "Salin format di atas, isi maklumat anda dan hantar semula."
)


def build_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📄 Jana Laporan", callback_data="cmd_report")],
        [InlineKeyboardButton("💳 Langgan", callback_data="cmd_subscribe"),
         InlineKeyboardButton("❌ Batalkan", callback_data="cmd_cancel")],
        [InlineKeyboardButton("📊 Status Saya", callback_data="cmd_status")],
    ])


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


async def handle_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "cmd_report":
        await generate_report(update, context)
    elif query.data == "cmd_subscribe":
        await subscribe(update, context)
    elif query.data == "cmd_cancel":
        await cancel_subscription(update, context)
    elif query.data == "cmd_status":
        await status(update, context)


async def generate_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not can_generate(chat_id):
        await update.effective_message.reply_text(
            f"⚠️ Anda telah menggunakan {FREE_REPORTS} laporan percuma anda.\n\n"
            "Hantar /subscribe untuk melanggan pada RM10/minggu."
        )
        return
    context.user_data["ready_to_generate"] = True
    await update.effective_message.reply_text(
        "🆕 Permulaan baru!\n\n" + INFO_REQUEST_MSG,
        parse_mode="Markdown",
    )


async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = get_user(chat_id)

    if user and (user.get("subscription_status") or "free") == "active":
        sub_end = user.get("subscription_end")
        if sub_end:
            end_dt = parse_dt(sub_end)
            if datetime.now(timezone.utc) < end_dt:
                customer_id = user.get("stripe_customer_id")
                # Check if subscription was cancelled — if so, reactivate it
                if customer_id:
                    try:
                        subs = stripe.Subscription.list(customer=customer_id, status="active")
                        cancelled_sub = next((s for s in subs.data if s.cancel_at_period_end), None)
                        if cancelled_sub:
                            stripe.Subscription.modify(cancelled_sub.id, cancel_at_period_end=False)
                            end_str = end_dt.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                            await update.effective_message.reply_text(
                                f"✅ *Langganan anda telah diaktifkan semula!*\n\n"
                                f"Aktif sehingga *{end_str}*.\n"
                                "Caj akan diteruskan secara automatik setiap minggu.",
                                parse_mode="Markdown",
                            )
                            return
                    except Exception as e:
                        logging.error(f"Reactivate subscription failed: {e}", exc_info=True)

                end_str = end_dt.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
                await update.effective_message.reply_text(
                    f"✅ Langganan anda masih aktif sehingga *{end_str}*.\n\n"
                    "Caj akan ditolak secara automatik pada tarikh tersebut.",
                    parse_mode="Markdown",
                )
                return

    bot_username = (await context.bot.get_me()).username
    checkout_params = dict(
        mode="subscription",
        line_items=[{"price": STRIPE_PRICE_ID, "quantity": 1}],
        client_reference_id=str(chat_id),
        success_url=f"https://t.me/{bot_username}",
        cancel_url=f"https://t.me/{bot_username}",
    )
    existing_customer = (user or {}).get("stripe_customer_id")
    if existing_customer:
        checkout_params["customer"] = existing_customer
    try:
        session = stripe.checkout.Session.create(**checkout_params)
    except Exception as e:
        logging.error(f"Stripe checkout creation failed: {e}", exc_info=True)
        await update.effective_message.reply_text("❌ Gagal mencipta sesi pembayaran. Cuba lagi atau hubungi admin.")
        return
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("💳 Bayar RM10/minggu", url=session.url)
    ]])
    await update.effective_message.reply_text(
        "💳 *Langganan Personality Insight AI*\n\n"
        "Harga: *RM10 / minggu*\n\n"
        "Klik butang di bawah untuk membayar:",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )


async def cancel_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = get_user(chat_id)

    if not user or (user.get("subscription_status") or "free") != "active":
        await update.effective_message.reply_text("❌ Anda tidak mempunyai langganan aktif.")
        return

    sub_end = user.get("subscription_end")
    end_str = ""
    if sub_end:
        end_dt = parse_dt(sub_end)
        end_str = f"\nAkses anda akan tamat pada *{end_dt.astimezone(MY_TZ).strftime('%d/%m/%Y %I:%M %p')}*."

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Ya, batalkan", callback_data="confirm_cancel"),
        InlineKeyboardButton("❌ Tidak", callback_data="abort_cancel"),
    ]])
    await update.effective_message.reply_text(
        "⚠️ *Adakah anda pasti ingin membatalkan langganan?*\n\n"
        f"Caj automatik akan dihentikan.{end_str}",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )


async def handle_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chat_id = update.effective_chat.id

    if query.data == "abort_cancel":
        await query.edit_message_text("👍 Langganan anda kekal aktif.")
        return

    user = get_user(chat_id)
    customer_id = (user or {}).get("stripe_customer_id")
    if not customer_id:
        await query.edit_message_text("❌ Maklumat langganan tidak dijumpai. Hubungi admin.")
        return

    try:
        subscriptions = stripe.Subscription.list(customer=customer_id, status="active")
        if not subscriptions.data:
            await query.edit_message_text("❌ Tiada langganan aktif dijumpai di Stripe.")
            return

        for sub in subscriptions.data:
            stripe.Subscription.modify(sub.id, cancel_at_period_end=True)

        user = get_user(chat_id)
        sub_end = user.get("subscription_end")
        end_str = ""
        if sub_end:
            end_dt = parse_dt(sub_end)
            end_str = f"\n\nAkses anda tamat pada *{end_dt.astimezone(MY_TZ).strftime('%d/%m/%Y %I:%M %p')}*."
        await query.edit_message_text(
            "✅ *Langganan anda telah dibatalkan.*\n\n"
            f"Anda masih boleh menggunakan bot sehingga tamat tempoh semasa.{end_str}\n\n"
            "Hantar /subscribe untuk melanggan semula.",
            parse_mode="Markdown",
        )
    except Exception as e:
        logging.error(f"Cancel subscription failed: {e}", exc_info=True)
        await query.edit_message_text("❌ Gagal membatalkan langganan. Cuba lagi atau hubungi admin.")


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=0)
        user = get_user(chat_id)

    sub_status = user.get("subscription_status") or "free"
    sub_end = user.get("subscription_end")

    if sub_status == "active" and sub_end:
        end_dt = parse_dt(sub_end)
        if datetime.now(timezone.utc) > end_dt:
            upsert_user(chat_id, subscription_status="inactive")
            sub_status = "inactive"

    if sub_status == "active" and sub_end:
        end_dt = parse_dt(sub_end)
        end_str = end_dt.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
        # Check if subscription is pending cancellation
        customer_id = user.get("stripe_customer_id")
        is_cancelled = False
        if customer_id:
            try:
                subs = stripe.Subscription.list(customer=customer_id, status="active")
                is_cancelled = any(s.cancel_at_period_end for s in subs.data)
            except Exception:
                pass
        if is_cancelled:
            msg = (
                f"📊 *Status Anda*\n\n"
                f"Plan: *Langganan Aktif* ✅ _(dibatalkan)_\n"
                f"Akses tamat: *{end_str}*\n\n"
                "Hantar /subscribe untuk aktifkan semula."
            )
        else:
            msg = (
                f"📊 *Status Anda*\n\n"
                f"Plan: *Langganan Aktif* ✅\n"
                f"Aktif sehingga: *{end_str}*\n"
                f"Caj seterusnya: *RM10 pada {end_str}*"
            )
    else:
        free_left = max(0, FREE_REPORTS - (user.get("reports_generated") or 0))
        msg = (
            f"📊 *Status Anda*\n\nPlan: *Free*\n"
            f"Laporan percuma berbaki: *{free_left}/{FREE_REPORTS}*\n\n"
            "Hantar /subscribe untuk melanggan pada RM10/minggu."
        )

    await update.effective_message.reply_text(msg, parse_mode="Markdown")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = update.message.text

    if not can_generate(chat_id):
        await update.effective_message.reply_text(
            f"⚠️ Anda telah menggunakan {FREE_REPORTS} laporan percuma anda.\n\n"
            "Hantar /subscribe untuk melanggan pada RM10/minggu."
        )
        return

    if not context.user_data.get("ready_to_generate"):
        reply = await asyncio.get_event_loop().run_in_executor(
            None, chat_with_user, chat_id, text
        )
        await update.effective_message.reply_text(reply)
        return

    has_date = bool(re.search(r'\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}', text))
    if not has_date:
        reply = await asyncio.get_event_loop().run_in_executor(
            None, chat_with_user, chat_id, text
        )
        await update.effective_message.reply_text(
            reply + "\n\n_Sila isi maklumat lengkap anda untuk jana laporan._",
            parse_mode="Markdown",
        )
        return

    context.user_data["ready_to_generate"] = False
    await update.effective_message.reply_text("⏳ Sedang menjana laporan anda, sila tunggu...")
    await context.bot.send_chat_action(chat_id=chat_id, action="upload_document")

    try:
        loop = asyncio.get_running_loop()
        pdf_buf, report_data = await loop.run_in_executor(
            None, lambda: run_report_pipeline(text)
        )
    except Exception as e:
        logging.error("Report generation failed", exc_info=True)
        await update.effective_message.reply_text(f"Gagal menjana laporan: {e}")
        return

    user = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=1)
    elif (user.get("subscription_status") or "free") != "active":
        upsert_user(chat_id, reports_generated=(user.get("reports_generated") or 0) + 1)

    await context.bot.send_document(
        chat_id=chat_id,
        document=pdf_buf,
        filename="Laporan_Potensi_Diri.pdf",
        caption="📄 Laporan Potensi Diri anda telah siap!",
    )

    nama = report_data.get("nama", "")
    await context.bot.send_message(
        chat_id=chat_id,
        text=f"📊 *Laporan Potensi Diri — {nama}*",
        parse_mode="Markdown",
    )
    for section_title, table_html in format_report_for_chat(report_data):
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"<b>{section_title}</b>\n{table_html}",
            parse_mode="HTML",
        )


# ── Run ───────────────────────────────────────────────────────────────────────

async def run_all():
    global tg_app

    # Start Stripe webhook server
    webhook_app = web.Application()
    webhook_app.router.add_post("/stripe/webhook", handle_stripe_webhook)
    runner = web.AppRunner(webhook_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", WEBHOOK_PORT)
    await site.start()
    logging.info(f"Stripe webhook server running on port {WEBHOOK_PORT}")

    # Start Telegram bot
    tg_app = Application.builder().token(TELEGRAM_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start))
    tg_app.add_handler(CommandHandler("menu", menu))
    tg_app.add_handler(CommandHandler("report", generate_report))
    tg_app.add_handler(CommandHandler("subscribe", subscribe))
    tg_app.add_handler(CommandHandler("cancel", cancel_subscription))
    tg_app.add_handler(CommandHandler("status", status))
    tg_app.add_handler(CallbackQueryHandler(handle_menu_callback, pattern="^cmd_"))
    tg_app.add_handler(CallbackQueryHandler(handle_cancel_callback, pattern="^(confirm|abort)_cancel$"))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    await tg_app.initialize()
    await tg_app.bot.set_my_commands([
        BotCommand("start", "Mulakan bot"),
        BotCommand("menu", "Menu utama"),
        BotCommand("report", "Jana laporan potensi diri"),
        BotCommand("subscribe", "Langgan RM10/minggu"),
        BotCommand("cancel", "Batalkan langganan"),
        BotCommand("status", "Semak status langganan"),
    ])
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True, poll_interval=1)
    print("Bot is running...")

    await asyncio.Event().wait()


def main():
    asyncio.run(run_all())


if __name__ == "__main__":
    main()
