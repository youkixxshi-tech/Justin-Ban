import asyncio
import os
import re
import threading
import time
import urllib.request
from flask import Flask
from telegram import ChatMemberUpdated, ChatPermissions, Update
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    ApplicationBuilder,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "9016977213:AAGKe9YzvLHXJ1SqOzTs8P6bxhcfPkj3XC0")
PORT = int(os.getenv("PORT", "10000"))
APP_URL = (os.getenv("APP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")

WARN_LIMIT = 3

# Runtime settings (Render free restart ဖြစ်ရင် default ပြန်ဖြစ်နိုင်တယ်)
WELCOME_TEXT = (
    "👋 မင်္ဂလာပါ {mention}!\n"
    "<b>{chat}</b> ထဲကို နွေးထွေးစွာ ကြိုဆိုပါတယ်။\n"
    "⚠️ Group ထဲ Link ပို့ခြင်း (spam/promotion) ခွင့်မပြုပါ။"
)
GOODBYE_TEXT = "👋 {mention} Group ထဲက ထွက်သွားပါပြီ။ ကံကောင်းပါစေ။"
RULES_TEXT = (
    "📜 <b>Group စည်းကမ်းများ</b>\n"
    "1. ခွင့်ပြုချက်မရှိဘဲ Link / Promotion များ မတင်ရ။\n"
    "2. ဆဲဆိုခြင်း၊ ရန်စခြင်းများ မပြုလုပ်ရ။\n"
    "3. Admin များ၏ ညွှန်ကြားချက်ကို လိုက်နာပါ။"
)

# user_warns[chat_id][user_id] = count
user_warns: dict[int, dict[int, int]] = {}

LINK_RE = re.compile(
    r"(https?://\S+|www\.\S+|(?:t\.me|telegram\.me|telegram\.dog)/\S+|\b[a-zA-Z0-9-]+\.(?:com|net|org|io|gg|me|xyz|ly|co|shop|store|tv|app|link|click|ru|cn)(?:/\S*)?)",
    re.IGNORECASE,
)


def esc_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def mention_user(user) -> str:
    name = esc_html(user.full_name or user.first_name or "Member")
    if user.username:
        return f"@{user.username}"
    return f'<a href="tg://user?id={user.id}">{name}</a>'


async def is_user_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup"):
        return False
    try:
        member = await context.bot.get_chat_member(chat.id, user_id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False


def extract_status_change(chat_member_update: ChatMemberUpdated):
    status_change = chat_member_update.difference().get("status")
    old_is_member, new_is_member = chat_member_update.difference().get("is_member", (None, None))

    if status_change is None:
        if old_is_member is not None and new_is_member is not None:
            if not old_is_member and new_is_member:
                return True
            if old_is_member and not new_is_member:
                return False
        return None

    was_member = status_change[0] in [
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.OWNER,
        ChatMemberStatus.ADMINISTRATOR,
    ] or (status_change[0] == ChatMemberStatus.RESTRICTED and old_is_member is True)

    is_member = status_change[1] in [
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.OWNER,
        ChatMemberStatus.ADMINISTRATOR,
    ] or (status_change[1] == ChatMemberStatus.RESTRICTED and new_is_member is True)

    return was_member, is_member


# --- Keep-Alive Web Server + Self-Ping ---
web_app = Flask(__name__)


@web_app.route("/")
@web_app.route("/health")
def home():
    return "Group Guard Bot is alive", 200


def run_web_server():
    web_app.run(host="0.0.0.0", port=PORT)


def self_ping_loop(interval_seconds: int = 600):
    if not APP_URL:
        print("APP_URL / RENDER_EXTERNAL_URL not set; relying on external Uptime monitor.")
        return

    ping_url = f"{APP_URL}/health"
    time.sleep(20)
    while True:
        try:
            with urllib.request.urlopen(ping_url, timeout=15) as resp:
                print(f"Self-ping {ping_url} -> {resp.status}")
        except Exception as e:
            print(f"Self-ping failed: {e}")
        time.sleep(interval_seconds)


# --- General & Admin Commands ---
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(
        "🛡️ <b>Group Guard Bot Ready!</b>\n"
        "• Group ဝင်/ထွက် နှုတ်ဆက် + Link ဖျက်/Ban\n"
        "• <code>/rules</code> — စည်းကမ်းကြည့်ရန်\n"
        "• Admin commands (reply): <code>/ban</code>, <code>/kick</code>, <code>/mute</code>, <code>/unmute</code>, <code>/warn</code>\n"
        "• Admin settings: <code>/setwelcome</code>, <code>/setrules</code>, <code>/unban &lt;id&gt;</code>",
        parse_mode="HTML",
    )


async def rules_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(RULES_TEXT, parse_mode="HTML")


async def setrules_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global RULES_TEXT
    msg = update.message
    user = update.effective_user
    if not msg or not user or not await is_user_admin(update, context, user.id):
        return
    new_rules = msg.text.partition(" ")[2].strip() if msg.text and " " in msg.text else ""
    if not new_rules:
        await msg.reply_text("အသုံးပြုပုံ: <code>/setrules စည်းကမ်းစာသား</code>", parse_mode="HTML")
        return
    RULES_TEXT = esc_html(new_rules)
    await msg.reply_text("✅ စည်းကမ်းစာသား ပြင်ပြီးပါပြီ။", parse_mode="HTML")


async def setwelcome_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global WELCOME_TEXT
    msg = update.message
    user = update.effective_user
    if not msg or not user or not await is_user_admin(update, context, user.id):
        return
    new_welcome = msg.text.partition(" ")[2].strip() if msg.text and " " in msg.text else ""
    if not new_welcome:
        await msg.reply_text(
            "အသုံးပြုပုံ: <code>/setwelcome မင်္ဂလာပါ {mention}, {chat} မှ ကြိုဆိုပါတယ်</code>",
            parse_mode="HTML",
        )
        return
    WELCOME_TEXT = new_welcome
    await msg.reply_text("✅ Welcome message ပြင်ပြီးပါပြီ။", parse_mode="HTML")


async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    actor = update.effective_user
    chat = update.effective_chat
    if not msg or not actor or not chat or chat.type not in ("group", "supergroup"):
        return
    if not await is_user_admin(update, context, actor.id):
        return
    if not msg.reply_to_message or not msg.reply_to_message.from_user:
        await msg.reply_text("Ban လုပ်ချင်သူရဲ့ message ကို reply လုပ်ပြီး <code>/ban</code> ရိုက်ပါ။", parse_mode="HTML")
        return

    target = msg.reply_to_message.from_user
    if await is_user_admin(update, context, target.id):
        await msg.reply_text("❌ Admin ကို Ban လို့မရပါ။")
        return

    try:
        await context.bot.ban_chat_member(chat.id, target.id)
        await msg.reply_text(f"🔨 {mention_user(target)} ကို Ban လုပ်လိုက်ပါပြီ။", parse_mode="HTML")
    except Exception as e:
        await msg.reply_text(f"❌ Ban မအောင်မြင်ပါ: {esc_html(str(e))}", parse_mode="HTML")


async def unban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    actor = update.effective_user
    chat = update.effective_chat
    if not msg or not actor or not chat or chat.type not in ("group", "supergroup"):
        return
    if not await is_user_admin(update, context, actor.id):
        return

    target_id = None
    if msg.reply_to_message and msg.reply_to_message.from_user:
        target_id = msg.reply_to_message.from_user.id
    elif context.args:
        try:
            target_id = int(context.args[0])
        except ValueError:
            pass

    if not target_id:
        await msg.reply_text("အသုံးပြုပုံ: <code>/unban &lt;user_id&gt;</code> (သို့ reply)", parse_mode="HTML")
        return

    try:
        await context.bot.unban_chat_member(chat.id, target_id, only_if_banned=True)
        await msg.reply_text(f"✅ User ID <code>{target_id}</code> ကို Unban လုပ်ပြီးပါပြီ။", parse_mode="HTML")
    except Exception as e:
        await msg.reply_text(f"❌ Unban မအောင်မြင်ပါ: {esc_html(str(e))}", parse_mode="HTML")


async def kick_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    actor = update.effective_user
    chat = update.effective_chat
    if not msg or not actor or not chat or chat.type not in ("group", "supergroup"):
        return
    if not await is_user_admin(update, context, actor.id):
        return
    if not msg.reply_to_message or not msg.reply_to_message.from_user:
        await msg.reply_text("ထုတ်ချင်သူရဲ့ message ကို reply လုပ်ပြီး <code>/kick</code> ရိုက်ပါ။", parse_mode="HTML")
        return

    target = msg.reply_to_message.from_user
    if await is_user_admin(update, context, target.id):
        await msg.reply_text("❌ Admin ကို Kick လုပ်လို့မရပါ။")
        return

    try:
        await context.bot.ban_chat_member(chat.id, target.id)
        await context.bot.unban_chat_member(chat.id, target.id, only_if_banned=True)
        await msg.reply_text(f"👢 {mention_user(target)} ကို Group ထဲက ထုတ်လိုက်ပါပြီ။", parse_mode="HTML")
    except Exception as e:
        await msg.reply_text(f"❌ Kick မအောင်မြင်ပါ: {esc_html(str(e))}", parse_mode="HTML")


async def mute_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    actor = update.effective_user
    chat = update.effective_chat
    if not msg or not actor or not chat or chat.type not in ("group", "supergroup"):
        return
    if not await is_user_admin(update, context, actor.id):
        return
    if not msg.reply_to_message or not msg.reply_to_message.from_user:
        await msg.reply_text("Mute လုပ်ချင်သူရဲ့ message ကို reply လုပ်ပြီး <code>/mute</code> ရိုက်ပါ။", parse_mode="HTML")
        return

    target = msg.reply_to_message.from_user
    if await is_user_admin(update, context, target.id):
        await msg.reply_text("❌ Admin ကို Mute လို့မရပါ။")
        return

    try:
        perms = ChatPermissions(can_send_messages=False)
        await context.bot.restrict_chat_member(chat.id, target.id, permissions=perms)
        await msg.reply_text(f"🔇 {mention_user(target)} ကို စာပို့ခွင့် ပိတ်လိုက်ပါပြီ။", parse_mode="HTML")
    except Exception as e:
        await msg.reply_text(f"❌ Mute မအောင်မြင်ပါ: {esc_html(str(e))}", parse_mode="HTML")


async def unmute_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    actor = update.effective_user
    chat = update.effective_chat
    if not msg or not actor or not chat or chat.type not in ("group", "supergroup"):
        return
    if not await is_user_admin(update, context, actor.id):
        return
    if not msg.reply_to_message or not msg.reply_to_message.from_user:
        await msg.reply_text("Unmute လုပ်ချင်သူရဲ့ message ကို reply လုပ်ပြီး <code>/unmute</code> ရိုက်ပါ။", parse_mode="HTML")
        return

    target = msg.reply_to_message.from_user
    try:
        perms = ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_video_notes=True,
            can_send_voice_notes=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
        )
        await context.bot.restrict_chat_member(chat.id, target.id, permissions=perms)
        await msg.reply_text(f"🔊 {mention_user(target)} ကို စာပို့ခွင့် ပြန်ဖွင့်ပေးလိုက်ပါပြီ။", parse_mode="HTML")
    except Exception as e:
        await msg.reply_text(f"❌ Unmute မအောင်မြင်ပါ: {esc_html(str(e))}", parse_mode="HTML")


async def warn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    actor = update.effective_user
    chat = update.effective_chat
    if not msg or not actor or not chat or chat.type not in ("group", "supergroup"):
        return
    if not await is_user_admin(update, context, actor.id):
        return
    if not msg.reply_to_message or not msg.reply_to_message.from_user:
        await msg.reply_text("Warn ပေးချင်သူရဲ့ message ကို reply လုပ်ပြီး <code>/warn</code> ရိုက်ပါ။", parse_mode="HTML")
        return

    target = msg.reply_to_message.from_user
    if await is_user_admin(update, context, target.id):
        await msg.reply_text("❌ Admin ကို Warn ပေးလို့မရပါ။")
        return

    chat_warns = user_warns.setdefault(chat.id, {})
    count = chat_warns.get(target.id, 0) + 1
    chat_warns[target.id] = count

    if count >= WARN_LIMIT:
        chat_warns[target.id] = 0
        try:
            await context.bot.ban_chat_member(chat.id, target.id)
            await msg.reply_text(
                f"🚫 {mention_user(target)} Warn {WARN_LIMIT}/{WARN_LIMIT} ပြည့်သည့်အတွက် Group မှ <b>Ban</b> လုပ်လိုက်ပါပြီ။",
                parse_mode="HTML",
            )
        except Exception as e:
            await msg.reply_text(f"❌ Ban မအောင်မြင်ပါ: {esc_html(str(e))}", parse_mode="HTML")
    else:
        await msg.reply_text(
            f"⚠️ {mention_user(target)} ကို သတိပေးလိုက်ပါပြီ ({count}/{WARN_LIMIT})။",
            parse_mode="HTML",
        )


# --- Member Join / Left & Auto Link Ban ---
async def track_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    result = extract_status_change(update.chat_member)
    if result is None:
        return

    if isinstance(result, bool):
        joined = result
        left = not result
    else:
        was_member, is_member = result
        joined = (not was_member) and is_member
        left = was_member and (not is_member)

    user = update.chat_member.new_chat_member.user
    chat_id = update.chat.id
    chat_title = esc_html(update.chat.title or "Group")

    if user.is_bot and user.id == context.bot.id:
        return

    if joined:
        text = WELCOME_TEXT.format(mention=mention_user(user), chat=chat_title)
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    elif left:
        text = GOODBYE_TEXT.format(mention=mention_user(user), chat=chat_title)
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")


async def check_link_and_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    if not msg or not user or not chat:
        return
    if chat.type not in ("group", "supergroup"):
        return

    content = msg.text or msg.caption or ""
    has_link = bool(LINK_RE.search(content))

    if not has_link:
        entities = (msg.entities or []) + (msg.caption_entities or [])
        for ent in entities:
            if ent.type in ("url", "text_link"):
                has_link = True
                break

    if not has_link:
        return

    if await is_user_admin(update, context, user.id):
        return

    try:
        await msg.delete()
    except Exception as e:
        print(f"Failed to delete link message: {e}")

    try:
        await context.bot.ban_chat_member(chat_id=chat.id, user_id=user.id)
        await context.bot.send_message(
            chat_id=chat.id,
            text=f"🚫 Link ပို့သည့်အတွက် {mention_user(user)} ကို Group မှ <b>Ban</b> လုပ်လိုက်ပါပြီ။",
            parse_mode="HTML",
        )
    except Exception as e:
        print(f"Failed to ban user {user.id}: {e}")


def main():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    threading.Thread(target=run_web_server, daemon=True).start()
    threading.Thread(target=self_ping_loop, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("rules", rules_cmd))
    app.add_handler(CommandHandler("setrules", setrules_cmd))
    app.add_handler(CommandHandler("setwelcome", setwelcome_cmd))
    app.add_handler(CommandHandler("ban", ban_cmd))
    app.add_handler(CommandHandler("unban", unban_cmd))
    app.add_handler(CommandHandler("kick", kick_cmd))
    app.add_handler(CommandHandler("mute", mute_cmd))
    app.add_handler(CommandHandler("unmute", unmute_cmd))
    app.add_handler(CommandHandler("warn", warn_cmd))
    app.add_handler(ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            check_link_and_ban,
        )
    )

    print("Rose-style Group Guard Bot running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
