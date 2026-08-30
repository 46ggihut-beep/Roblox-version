import os
import asyncio
import threading
from datetime import datetime, timedelta, timezone
import aiohttp
import discord
from flask import Flask

# ====== CẤU HÌNH ======
TOKEN = os.getenv("DISCORD_TOKEN")
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "0"))
BASE_UPDATE_SECONDS = int(os.getenv("UPDATE_SECONDS", "20"))

WEAO_HEADERS = {"User-Agent": "WEAO-3PService"}
VERSIONS_URL = "https://weao.xyz/api/versions/current"

VN_TZ = timezone(timedelta(hours=7))

# ====== WEB SERVER GIỮ RENDER KHÔNG NGỦ ======
web_app = Flask(__name__)


@web_app.route("/")
def home():
    return "Roblox version status bot is running."


def run_web():
    port = int(os.getenv("PORT", "10000"))
    web_app.run(host="0.0.0.0", port=port)


def to_vn_time(date_str):
    """
    WEAO trả ngày dạng '9/17/2025, 8:57:32 PM UTC'.
    Chuyển sang giờ Việt Nam (UTC+7), format dd/mm/yyyy HH:MM:SS.
    Nếu parse lỗi (WEAO đổi format), trả lại chuỗi gốc để không crash.
    """
    if not date_str or date_str == "?":
        return date_str
    cleaned = date_str.replace(" UTC", "").strip()
    formats = ["%m/%d/%Y, %I:%M:%S %p", "%m/%d/%Y, %H:%M:%S"]
    for fmt in formats:
        try:
            dt_utc = datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
            dt_vn = dt_utc.astimezone(VN_TZ)
            return dt_vn.strftime("%d/%m/%Y %H:%M:%S") + " (giờ VN)"
        except ValueError:
            continue
    return date_str


intents = discord.Intents.default()
client = discord.Client(intents=intents)

status_message_id = None
last_payload_hash = None
loop_started = False

EMBED_TITLE = "🎮 Roblox Version Status"


async def fetch_json(session, url):
    """Trả về (data, retry_after_seconds). retry_after != None nghĩa là bị rate limit (429)."""
    try:
        async with session.get(url, headers=WEAO_HEADERS, timeout=15) as resp:
            if resp.status == 429:
                try:
                    body = await resp.json()
                    wait_s = body.get("rateLimitInfo", {}).get("remainingTime", 60)
                except Exception:
                    wait_s = 60
                return None, max(int(wait_s), 5)
            if resp.status != 200:
                return None, None
            return await resp.json(), None
    except Exception as e:
        print(f"Lỗi fetch {url}: {e}")
        return None, None


def build_embed(versions):
    embed = discord.Embed(title=EMBED_TITLE, color=0x2b2d31)

    lines = []
    if versions.get("Windows"):
        lines.append(
            f"🪟 **Windows** `{versions.get('Windows','?')}`\n"
            f"　└ Cập nhật: {to_vn_time(versions.get('WindowsDate'))}"
        )
    if versions.get("Mac"):
        lines.append(
            f"🍎 **Mac** `{versions.get('Mac','?')}`\n"
            f"　└ Cập nhật: {to_vn_time(versions.get('MacDate'))}"
        )
    if versions.get("Android"):
        lines.append(
            f"🤖 **Android** `{versions.get('Android','?')}`\n"
            f"　└ Cập nhật: {to_vn_time(versions.get('AndroidDate'))}"
        )
    if versions.get("iOS"):
        lines.append(
            f"📱 **iOS** `{versions.get('iOS','?')}`\n"
            f"　└ Cập nhật: {to_vn_time(versions.get('iOSDate'))}"
        )

    embed.description = "\n\n".join(lines) if lines else "Không lấy được dữ liệu."

    now_vn = datetime.now(timezone.utc).astimezone(VN_TZ).strftime("%d/%m/%Y %H:%M:%S")
    embed.set_footer(text=f"Nguồn: weao.xyz • Cập nhật lúc {now_vn} (giờ VN)")
    return embed


async def find_existing_status_message():
    """Sau khi bot khởi động lại (redeploy), tự dò tin nhắn status cũ để EDIT tiếp thay vì tạo tin mới."""
    channel = client.get_channel(CHANNEL_ID)
    if channel is None:
        return None
    try:
        async for msg in channel.history(limit=50):
            if msg.author.id == client.user.id and msg.embeds:
                if msg.embeds[0].title == EMBED_TITLE:
                    return msg.id
    except Exception as e:
        print(f"Không dò được lịch sử kênh: {e}")
    return None


async def send_or_edit(embed):
    global status_message_id
    channel = client.get_channel(CHANNEL_ID)
    if channel is None:
        print("Không tìm thấy channel, kiểm tra lại CHANNEL_ID.")
        return
    try:
        if status_message_id is None:
            msg = await channel.send(embed=embed)
            status_message_id = msg.id
        else:
            msg = await channel.fetch_message(status_message_id)
            await msg.edit(embed=embed)
    except discord.NotFound:
        msg = await channel.send(embed=embed)
        status_message_id = msg.id
    except Exception as e:
        print(f"Lỗi khi gửi/sửa tin nhắn: {e}")


async def status_loop():
    global last_payload_hash, status_message_id
    await client.wait_until_ready()

    if status_message_id is None:
        status_message_id = await find_existing_status_message()
        if status_message_id:
            print(f"Tìm thấy tin nhắn status cũ (ID {status_message_id}), sẽ tiếp tục edit tin này.")
        else:
            print("Chưa có tin nhắn status cũ, lần cập nhật đầu sẽ tạo tin mới.")

    async with aiohttp.ClientSession() as session:
        while not client.is_closed():
            versions, retry_after = await fetch_json(session, VERSIONS_URL)

            if retry_after:
                print(f"Bị WEAO rate limit, đợi {retry_after}s rồi thử lại...")
                await asyncio.sleep(retry_after)
                continue

            if versions is None:
                print("Không lấy được dữ liệu versions, thử lại sau.")
                await asyncio.sleep(BASE_UPDATE_SECONDS)
                continue

            payload_hash = hash(str(versions))
            if payload_hash != last_payload_hash:
                embed = build_embed(versions)
                await send_or_edit(embed)
                last_payload_hash = payload_hash
                print("Đã phát hiện thay đổi version Roblox, cập nhật tin nhắn.")

            await asyncio.sleep(BASE_UPDATE_SECONDS)


@client.event
async def on_ready():
    global loop_started
    print(f"Đã đăng nhập: {client.user}")
    if not loop_started:
        loop_started = True
        client.loop.create_task(status_loop())


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Thiếu DISCORD_TOKEN trong biến môi trường!")
    if CHANNEL_ID == 0:
        raise SystemExit("Thiếu CHANNEL_ID trong biến môi trường!")

    threading.Thread(target=run_web, daemon=True).start()
    client.run(TOKEN)
