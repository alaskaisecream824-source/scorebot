import asyncio
import os
import math
import logging
from datetime import datetime, timedelta, timezone

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message, CallbackQuery, ChatJoinRequest,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
DB_PATH = os.getenv("DB_PATH", "users.db")
WELCOME_TEXT = os.getenv(
    "WELCOME_TEXT",
    "Xush kelibsiz! Siz yangiliklarga obuna bo‘ldingiz."
)

if not BOT_TOKEN:
    raise RuntimeError(".env faylida BOT_TOKEN qiymatini kiriting.")
if not ADMIN_IDS:
    raise RuntimeError(".env faylida kamida bitta ADMIN_IDS qiymatini kiriting.")

logging.basicConfig(level=logging.INFO)
bot = Bot(BOT_TOKEN)
dp = Dispatcher()

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

async def db():
    return await aiosqlite.connect(DB_PATH)

async def init_db():
    async with aiosqlite.connect(DB_PATH) as con:
        await con.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            joined_at TEXT NOT NULL,
            last_active TEXT NOT NULL,
            opted_out INTEGER NOT NULL DEFAULT 0
        )""")
        await con.commit()

async def save_user(user):
    stamp = now_iso()
    async with aiosqlite.connect(DB_PATH) as con:
        await con.execute("""
        INSERT INTO users(user_id, username, first_name, joined_at, last_active, opted_out)
        VALUES(?, ?, ?, ?, ?, 0)
        ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username,
            first_name=excluded.first_name,
            last_active=excluded.last_active
        """, (user.id, user.username, user.first_name, stamp, stamp))
        await con.commit()

async def touch_user(user_id):
    async with aiosqlite.connect(DB_PATH) as con:
        await con.execute("UPDATE users SET last_active=? WHERE user_id=?", (now_iso(), user_id))
        await con.commit()

def is_admin(user_id):
    return user_id in ADMIN_IDS


def channel_matches(chat):
    """Accept either a numeric channel ID (recommended) or @public_username."""
    configured = CHANNEL_ID.strip()
    if not configured:
        return True
    if configured.startswith("@"):
        return (getattr(chat, "username", None) or "").lower() == configured[1:].lower()
    try:
        return chat.id == int(configured)
    except ValueError:
        logging.error(
            "CHANNEL_ID must be a numeric ID (for example -100...) or @username; got %r",
            configured,
        )
        return False

def main_menu():
    kb = InlineKeyboardBuilder()
    kb.button(text="📊 Statistika", callback_data="stats")
    kb.button(text="👥 Foydalanuvchilar bazasi", callback_data="users:0")
    kb.button(text="📣 Xabar yuborish", callback_data="broadcast")
    kb.button(text="⚙️ Sozlamalar", callback_data="settings")
    kb.adjust(2, 2)
    return kb.as_markup()

async def count_users():
    async with aiosqlite.connect(DB_PATH) as con:
        cur = await con.execute("SELECT COUNT(*) FROM users")
        return (await cur.fetchone())[0]

async def count_active(days):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as con:
        cur = await con.execute("SELECT COUNT(*) FROM users WHERE last_active >= ?", (since,))
        return (await cur.fetchone())[0]

async def stats_text():
    total = await count_users()
    a1 = await count_active(1)
    a7 = await count_active(7)
    a30 = await count_active(30)
    return (
        "📊 <b>Bot statistikasi</b>\n\n"
        f"Jami foydalanuvchilar: <b>{total}</b>\n"
        f"So‘nggi 24 soatda faol: <b>{a1}</b>\n"
        f"So‘nggi 7 kunda faol: <b>{a7}</b>\n"
        f"So‘nggi 30 kunda faol: <b>{a30}</b>"
    )

async def users_page(page):
    limit = 10
    offset = page * limit
    async with aiosqlite.connect(DB_PATH) as con:
        cur = await con.execute(
            "SELECT user_id, username, first_name, last_active, opted_out "
            "FROM users ORDER BY last_active DESC LIMIT ? OFFSET ?", (limit, offset)
        )
        rows = await cur.fetchall()
        cur = await con.execute("SELECT COUNT(*) FROM users")
        total = (await cur.fetchone())[0]

    lines = [f"👥 <b>Foydalanuvchilar</b> — jami {total} ta\n"]
    for uid, username, first_name, last_active, opted_out in rows:
        label = f"@{username}" if username else (first_name or "Ismsiz")
        status = "🔕" if opted_out else "🔔"
        lines.append(f"{status} <code>{uid}</code> — {label}")
    if not rows:
        lines.append("Hozircha foydalanuvchilar yo‘q.")
    kb = InlineKeyboardBuilder()
    if page > 0:
        kb.button(text="⬅️", callback_data=f"users:{page-1}")
    if offset + limit < total:
        kb.button(text="➡️", callback_data=f"users:{page+1}")
    kb.button(text="🏠 Menyuga qaytish", callback_data="home")
    kb.adjust(2)
    return "\n".join(lines), kb.as_markup()

class ActivityMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user and getattr(event, "chat", None) and event.chat.type == ChatType.PRIVATE:
            await touch_user(user.id)
        return await handler(event, data)

dp.message.middleware(ActivityMiddleware())
dp.callback_query.middleware(ActivityMiddleware())

@dp.message(CommandStart())
async def start(message: Message):
    if message.chat.type != ChatType.PRIVATE:
        return
    await save_user(message.from_user)
    await message.answer(WELCOME_TEXT)
    if is_admin(message.from_user.id):
        await message.answer("Administrator paneli:", reply_markup=main_menu())

@dp.message(Command("admin"))
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    await touch_user(message.from_user.id)
    await message.answer("Administrator paneli:", reply_markup=main_menu())

@dp.callback_query(F.data == "unsubscribe")
async def unsubscribe(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as con:
        await con.execute("UPDATE users SET opted_out=1 WHERE user_id=?", (call.from_user.id,))
        await con.commit()
    await call.answer("Xabarlar yuborilishi o‘chirildi")
    await call.message.edit_text("Siz xabarlarni olishni o‘chirdingiz. Qayta yoqish uchun /start buyrug‘ini yuboring.")

@dp.callback_query(F.data == "home")
async def home(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    await call.message.edit_text("Administrator paneli:", reply_markup=main_menu())
    await call.answer()

@dp.callback_query(F.data == "stats")
async def show_stats(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    await call.message.edit_text(await stats_text(), reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🏠 Menyuga qaytish", callback_data="home")]]
    ))
    await call.answer()

@dp.callback_query(F.data.startswith("users:"))
async def show_users(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    page = int(call.data.split(":")[1])
    text, markup = await users_page(page)
    await call.message.edit_text(text, reply_markup=markup)
    await call.answer()

@dp.callback_query(F.data == "settings")
async def settings(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    channel = CHANNEL_ID or "kiritilmagan"
    await call.message.edit_text(
        "⚙️ <b>Sozlamalar</b>\n\n"
        f"Arizalar kanali: <code>{channel}</code>\n"
        f"Administratorlar soni: <b>{len(ADMIN_IDS)}</b>\n\n"
        "Salomlashuv matni va ulanish sozlamalarini .env faylida o‘zgartirish mumkin.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏠 Menyuga qaytish", callback_data="home")]
        ])
    )
    await call.answer()

@dp.message(Command("cancel"))
async def cancel(message: Message):
    if is_admin(message.from_user.id):
        await message.answer("Amal bekor qilindi.", reply_markup=main_menu())

# Admin's next message is treated as a broadcast draft only after /broadcast is armed.
broadcast_armed = set()
broadcast_drafts = {}

@dp.callback_query(F.data == "broadcast")
async def arm_broadcast(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    broadcast_armed.add(call.from_user.id)
    await call.message.answer("Yuboriladigan xabar matnini yoki izohli rasmni yuboring. Bekor qilish uchun /cancel buyrug‘ini yuboring.")
    await call.answer()

@dp.message(F.chat.type == ChatType.PRIVATE)
async def capture_broadcast(message: Message):
    uid = message.from_user.id
    if not is_admin(uid) or uid not in broadcast_armed:
        return
    if message.text and message.text.startswith("/"):
        return
    broadcast_armed.discard(uid)
    broadcast_drafts[uid] = message.message_id
    preview = message.text or message.caption or "Media xabar"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Yuborishni tasdiqlash", callback_data="broadcast:confirm")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="broadcast:cancel")]
    ])
    await message.answer(
        "Xabar ko‘rinishi:\n\n"
        f"{preview[:1500]}\n\n"
        "Qabul qiluvchilar: xabar olishni o‘chirmagan barcha foydalanuvchilar. Yuborilsinmi?",
        reply_markup=kb
    )

@dp.callback_query(F.data == "broadcast:cancel")
async def cancel_broadcast(call: CallbackQuery):
    broadcast_drafts.pop(call.from_user.id, None)
    await call.message.edit_text("Xabar yuborish bekor qilindi.")
    await call.answer()

@dp.callback_query(F.data == "broadcast:confirm")
async def confirm_broadcast(call: CallbackQuery):
    uid = call.from_user.id
    if not is_admin(uid):
        await call.answer("Ruxsat yo‘q", show_alert=True)
        return
    source_id = broadcast_drafts.pop(uid, None)
    if not source_id:
        await call.answer("Xabar qoralamasi topilmadi", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as con:
        cur = await con.execute("SELECT user_id FROM users WHERE opted_out=0")
        recipients = [r[0] for r in await cur.fetchall()]
    sent = failed = 0
    await call.message.edit_text(f"Xabar yuborish boshlandi. Qabul qiluvchilar: {len(recipients)}")
    for target_id in recipients:
        try:
            await bot.copy_message(chat_id=target_id, from_chat_id=uid, message_id=source_id)
            sent += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            failed += 1
            async with aiosqlite.connect(DB_PATH) as con:
                await con.execute("UPDATE users SET opted_out=1 WHERE user_id=?", (target_id,))
                await con.commit()
        await asyncio.sleep(0.05)
    await call.message.answer(
        f"✅ Yuborish yakunlandi.\nYetkazildi: {sent}\nYetkazilmadi: {failed}",
        reply_markup=main_menu()
    )
    await call.answer()

@dp.chat_join_request()
async def approve_join_request(request: ChatJoinRequest):
    logging.info(
        "JOIN REQUEST RECEIVED: chat_id=%s chat_username=@%s user_id=%s user_chat_id=%s",
        request.chat.id,
        getattr(request.chat, "username", None),
        request.from_user.id,
        request.user_chat_id,
    )

    if not channel_matches(request.chat):
        logging.warning(
            "JOIN REQUEST IGNORED: configured CHANNEL_ID=%r does not match chat_id=%s username=@%s",
            CHANNEL_ID,
            request.chat.id,
            getattr(request.chat, "username", None),
        )
        return

    # Save the applicant's Telegram ID for the database.
    await save_user(request.from_user)

    # Telegram permits this temporary private contact only before processing
    # the join request, so send the message before approving.
    try:
        await bot.send_message(
            chat_id=request.user_chat_id,
            text="Arizangiz qabul qilindi! Hozir uni tasdiqlaymiz va sizni kanalga qo‘shamiz.",
        )
        logging.info("WELCOME SENT to applicant user_id=%s", request.from_user.id)
    except Exception:
        logging.exception(
            "WELCOME FAILED for applicant user_id=%s via user_chat_id=%s",
            request.from_user.id,
            request.user_chat_id,
        )

    try:
        await bot.approve_chat_join_request(
            chat_id=request.chat.id,
            user_id=request.from_user.id,
        )
        logging.info("JOIN REQUEST APPROVED for user_id=%s", request.from_user.id)
    except Exception:
        logging.exception("JOIN APPROVAL FAILED for user_id=%s", request.from_user.id)

async def main():
    await init_db()
    logging.info("Bot started")
    await dp.start_polling(
        bot,
        allowed_updates=["message", "callback_query", "chat_join_request"],
    )

if __name__ == "__main__":
    asyncio.run(main())
