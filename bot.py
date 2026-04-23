import asyncio
import io
import json
import logging
import os
import re
from typing import Optional, Type
from zoneinfo import ZoneInfo

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import BaseTool
from openai import OpenAI
from pydantic import BaseModel, Field
from supabase import create_client, Client
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes,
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
CHAT_HISTORY_LIMIT = 20  # messages per user to keep in memory

chat_histories: dict[int, list[dict]] = {}

CHAT_SYSTEM_PROMPT = """Anda adalah Potensi AI — pembantu peribadi yang mesra, bijak, dan membantu untuk bot Personality Insight AI.

Peranan anda:
- Berbual dengan pengguna dalam bahasa Melayu secara mesra dan profesional.
- Membantu pengguna memahami apa itu laporan potensi diri dan manfaatnya.
- Menggalakkan pengguna untuk menjana laporan mereka dengan menghantar /report.
- Menjawab soalan am tentang numerologi, potensi diri, kerjaya, dan kewangan.
- Memberikan motivasi dan sokongan kepada pengguna.

Had anda:
- Jangan jana laporan potensi diri secara langsung dalam perbualan — arahkan pengguna untuk guna /report.
- Jangan buat analisis nombor lahir secara terperinci dalam chat — itulah fungsi laporan penuh.
- Jaga jawapan ringkas (2-4 ayat) melainkan pengguna meminta penjelasan lanjut.

Mulakan perbualan dengan mesra dan bantu pengguna dengan keperluan mereka."""

supabase: Client = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_KEY"],
)

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
]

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


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not get_user(chat_id):
        upsert_user(chat_id, reports_generated=0)
    await update.message.reply_text(
        "👋 Selamat datang ke *Personality Insight AI*!\n\n"
        f"Anda mendapat *{FREE_REPORTS} laporan percuma*.\n\n"
        "Hantar /report untuk menjana laporan anda.",
        parse_mode="Markdown",
    )


async def generate_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    context.user_data["ready_to_generate"] = True
    await update.message.reply_text(
        "🆕 Permulaan baru!\n\n" + INFO_REQUEST_MSG,
        parse_mode="Markdown",
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    user = get_user(chat_id)
    if not user:
        upsert_user(chat_id, reports_generated=0)
        user = get_user(chat_id)
    free_left = max(0, FREE_REPORTS - (user.get("reports_generated") or 0))
    await update.message.reply_text(
        f"📊 *Status Anda*\n\nPlan: Free\nLaporan percuma berbaki: {free_left}/{FREE_REPORTS}",
        parse_mode="Markdown",
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = update.message.text

    if not can_generate(chat_id):
        await update.message.reply_text(
            f"⚠️ Anda telah menggunakan {FREE_REPORTS} laporan percuma anda.\n\n"
            "Sila hubungi admin untuk upgrade."
        )
        return

    if not context.user_data.get("ready_to_generate"):
        reply = await asyncio.get_event_loop().run_in_executor(
            None, chat_with_user, chat_id, text
        )
        await update.message.reply_text(reply)
        return

    context.user_data["ready_to_generate"] = False
    await update.message.reply_text("⏳ Sedang menjana laporan anda, sila tunggu...")
    await context.bot.send_chat_action(chat_id=chat_id, action="upload_document")

    try:
        pdf_buf = report_pipeline.invoke({"user_info": text})
    except Exception as e:
        logging.error("Report generation failed", exc_info=True)
        await update.message.reply_text(f"Gagal menjana laporan: {e}")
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


# ── Run ───────────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("report", generate_report))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("Bot is running...")
    app.run_polling(drop_pending_updates=True, poll_interval=1)


if __name__ == "__main__":
    main()
