import asyncio
import re
import time
from collections import defaultdict, deque

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.client.default import DefaultBotProperties

import gate
from config import BOT_TOKEN, COOLDOWN_SECONDS, HOURLY_CARD_LIMIT, AUTH_RETRY

START_TIME = time.time()
dp = Dispatcher()

_cooldown: dict[int, float] = {}
_hourly: dict[int, deque] = defaultdict(deque)
_processing: set[int] = set()

_auth_lock = asyncio.Lock()
_auth_cache = {"auth": None, "merch": None, "ts": 0.0}
AUTH_TTL = 600

_BOLD_MAP = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
    "𝑨𝑩𝑪𝑫𝑬𝑭𝑮𝑯𝑰𝑱𝑲𝑳𝑴𝑵𝑶𝑷𝑸𝑹𝑺𝑻𝑼𝑽𝑾𝑿𝒀𝒁𝒂𝒃𝒄𝒅𝒆𝒇𝒈𝒉𝒊𝒋𝒌𝒍𝒎𝒏𝒐𝒑𝒒𝒓𝒔𝒕𝒖𝒗𝒘𝒙𝒚𝒛𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗",
)


def _b(s: str) -> str:
    return str(s).translate(_BOLD_MAP)


_CARD_RE = re.compile(r"(\d{13,19})\s*[|/]\s*(\d{1,2})\s*[|/]\s*(\d{2,4})\s*[|/]\s*(\d{3,4})")


def extract_card(text: str) -> str | None:
    if not text:
        return None
    m = _CARD_RE.search(text)
    if not m:
        return None
    cc, mm, yy, cvv = m.group(1), m.group(2).zfill(2), m.group(3), m.group(4)
    return f"{cc}|{mm}|{yy}|{cvv}"


def _luhn_valid(card_str: str) -> bool:
    parts = card_str.replace("/", "|").split("|")
    if not parts:
        return False
    return gate.luhn_ok(parts[0])


def _fmt_uptime() -> str:
    delta = int(time.time() - START_TIME)
    d, rem = divmod(delta, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d: parts.append(f"{d}d")
    if h: parts.append(f"{h}h")
    parts.append(f"{m}m")
    parts.append(f"{s}s")
    return " ".join(parts)


def _can_use(user_id: int) -> tuple[bool, int]:
    now = time.time()
    if user_id in _cooldown:
        left = COOLDOWN_SECONDS - (now - _cooldown[user_id])
        if left > 0:
            return False, int(left) + 1
    dq = _hourly[user_id]
    while dq and now - dq[0] > 3600:
        dq.popleft()
    if len(dq) >= HOURLY_CARD_LIMIT:
        return False, 0
    return True, 0


def _mark_use(user_id: int) -> None:
    now = time.time()
    _cooldown[user_id] = now
    _hourly[user_id].append(now)


async def _get_auth() -> tuple[str | None, str | None]:
    async with _auth_lock:
        now = time.time()
        if _auth_cache["auth"] and now - _auth_cache["ts"] < AUTH_TTL:
            return _auth_cache["auth"], _auth_cache["merch"]
        sess = gate.requests.Session()
        sess.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/148.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-GB,en;q=0.9",
        })
        auth = merch = None
        for _ in range(AUTH_RETRY + 1):
            try:
                auth, merch = await asyncio.get_event_loop().run_in_executor(
                    None, gate.extract_auth, sess
                )
            except Exception:
                auth, merch = None, None
            if auth:
                break
        if auth:
            _auth_cache["auth"] = auth
            _auth_cache["merch"] = merch
            _auth_cache["ts"] = time.time()
        return auth, merch


def _build_ui(card_str: str, r: dict) -> str:
    status = r["status"]

    if status == "PASSED":
        header = "『 𝑷𝑨𝑺𝑺𝑬𝑫 』 ✔️"
    elif status == "OTP_REQUIRED":
        header = "『 𝑶𝑻𝑷_𝑹𝑬𝑸𝑼𝑰𝑹𝑬𝑫 』 🔐"
    elif status in ("NOT_ENROLLED", "FAILED"):
        header = "『 𝑹𝑬𝑱𝑬𝑪𝑻𝑬𝑫 』 ✖"
    elif status == "ERROR":
        header = "『 𝑬𝑹𝑹𝑶𝑹 』 ⚠️"
    else:
        header = f"『 {_b(status)} 』 ❓"

    bin_info = r.get("bin_info") or "Unknown"
    issuer = "Unknown"
    country = "Unknown"
    if bin_info and "·" in bin_info:
        left, _, right = bin_info.partition("·")
        bank_cc = right.strip()
        if "(" in bank_cc and bank_cc.endswith(")"):
            issuer = bank_cc[: bank_cc.rfind("(")].strip()
            country = bank_cc[bank_cc.rfind("(") + 1 : -1].strip()
        else:
            issuer = bank_cc
    elif bin_info:
        issuer = bin_info

    score = r.get("score", 0)
    rating = r.get("rating", "-")
    why = r.get("reasons", "") or "-"
    elapsed = r.get("time", 0.0)

    if status in ("NOT_ENROLLED", "FAILED"):
        return (
            f"{header}\n"
            f"\n"
            f"➤ {_b('Card')} : <code>{card_str}</code>\n"
            f"➤ {_b('Gateway')} : Braintree 3DS\n"
            f"➤ {_b('Response')} : {r.get('message', '-')}\n"
            f"{_b('Why')} : {why}\n"
            f"Fraud Score: {score}/100 ({rating})\n"
            f"╭━━「 {_b('INFO')} 」\n"
            f"┃ ◇ {_b('Issuer')} ⌇ {issuer}\n"
            f"┃ ◇ {_b('Country')} ⌇ {country}\n"
            f"╰━━━━━━━━\n"
            f"◉ {_b('Time')} ⌇ ({elapsed:.2f}) {_b('Seconds')}"
        )

    return (
        f"{header}\n"
        f"\n"
        f"➤ {_b('Card')} ⌇ <code>{card_str}</code>\n"
        f"➤ {_b('Gateway')} ⌇ Braintree 3DS\n"
        f"➤ {_b('Response')} ⌇ {_b(r.get('message', '-'))}\n"
        f"\n"
        f"╭━━「 {_b('INFO')} 」\n"
        f"┃ ◇ {_b('Issuer')} ⌇ {issuer}\n"
        f"┃ ◇ {_b('Country')} ⌇ {country}\n"
        f"╰━━━━━━━━\n"
        f"\n"
        f"◉ {_b('Time')} ⌇ ({elapsed:.2f}) {_b('Seconds')}"
    )


@dp.message(Command("start"))
async def cmd_start(msg: Message):
    text = (
        "<b>Welcome to @SoenxV1Bot</b>\n"
        "\n"
        "<b>Gate</b> : <code>Braintree 3DS Authentication (mono)</code>\n"
        "<b>Command</b> : <code>/vbv</code>\n"
        "Usage : <b>/vbv</b> <code>4111111111111111|12|27|123</code>\n"
        "\n"
        "<b>Updates</b> : <a href='https://t.me/SoenxV1'>@SoenxV1</a>"
    )
    await msg.reply(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@dp.message(Command("uptime"))
async def cmd_uptime(msg: Message):
    await msg.reply(f"Uptime: {_fmt_uptime()}")


@dp.message(F.document)
async def on_document(msg: Message):
    name = (msg.document.file_name or "").lower()
    if name.endswith(".txt"):
        await msg.reply("Please send text, currently I don't accept .txt files")
    else:
        await msg.reply("Unsupported file. Please send cards as text.")


@dp.message(F.text)
async def on_text(msg: Message):
    text = (msg.text or "").strip()
    if not text:
        return

    is_cmd = text.startswith("/vbv") or text.startswith(".vbv")
    if not is_cmd:
        return

    uid = msg.from_user.id

    if uid in _processing:
        await msg.reply("Your card is processing right now, please wait for this check to complete")
        return

    # extract card from inline or replied message
    source_text = text
    if " " not in text and msg.reply_to_message and msg.reply_to_message.text:
        source_text = msg.reply_to_message.text
    card = extract_card(source_text)
    if not card:
        await msg.reply("Card number is invalid")
        return

    allowed, wait_s = _can_use(uid)
    if not allowed:
        if wait_s > 0:
            await msg.reply(f"Do Not Honour : wait {wait_s}s to use another command")
        return
    _mark_use(uid)

    _processing.add(uid)
    try:
        proc = await msg.reply("Processing Please wait...\n[1/2] Val***te***...")
        if not _luhn_valid(card):
            await proc.edit_text(
                "『 𝑰𝑵𝑽𝑨𝑳𝑰𝑫 』 ✖\n\n"
                f"➤ {_b('Card')} ⌇ <code>{card}</code>\n"
                f"➤ {_b('Response')} ⌇ Card number is invalid",
                parse_mode=ParseMode.HTML,
            )
            return

        await proc.edit_text("Processing Please wait...\n[1/2] Val***te***... done\n[2/2] Aut**h***...")

        auth, merch = await _get_auth()
        if not auth:
            await proc.edit_text(
                "『 𝑺𝑰𝑻𝑬 𝑫𝑬𝑨𝑫 』 ⚠️\n\n"
                f"➤ {_b('Gateway')} ⌇ Braintree 3DS\n"
                f"➤ {_b('Note')} ⌇ Site is dead — contact admin to renew fast",
                parse_mode=ParseMode.HTML,
            )
            return

        sess = gate.requests.Session()
        sess.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/148.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-GB,en;q=0.9",
        })
        try:
            r = await asyncio.get_event_loop().run_in_executor(
                None, gate.check_card, sess, auth, merch, card
            )
        except Exception:
            await proc.edit_text(
                "『 𝑬𝑹𝑹𝑶𝑹 』 ⚠️\n\n"
                f"➤ {_b('Card')} ⌇ <code>{card}</code>\n"
                f"➤ {_b('Gateway')} ⌇ Braintree 3DS\n"
                f"➤ {_b('Response')} ⌇ Internal error, try again",
                parse_mode=ParseMode.HTML,
            )
            return

        await proc.edit_text(_build_ui(card, r), parse_mode=ParseMode.HTML)
    finally:
        _processing.discard(uid)


async def main():
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
