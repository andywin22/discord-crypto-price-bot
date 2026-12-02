import os
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv('Discord_Token')
channel_id = int(os.getenv('Discord_channel_id'))

handler = logging.FileHandler(filename='discord.log', encoding='utf-8', mode='w')
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix='!', intents=intents, help_command=None)

coin_checking_time = 10  # 貨幣更新時間（分鐘）
list_update_time = 1     # 表單刷新時間（小時）
alert_checking_time = 10 # 價格提醒檢查間隔（秒）


@bot.event
async def on_ready():
    print(f'We have logged in as {bot.user}')
    now_tpe = datetime.now(ZoneInfo("Asia/Taipei"))
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)

    await channel.send(f'Bot is online!\n目前台灣時間：{now_tpe:%Y-%m-%d %H:%M:%S}')

    # 先讀取一次歷史設定，讓下方 change_interval 套用正確的時間間隔
    await load_watchlist(channel)
    coins_checking.change_interval(minutes=coin_checking_time)
    list_update.change_interval(hours=list_update_time)

    if not coins_checking.is_running():
        coins_checking.start()

    if not list_update.is_running():
        list_update.start()

    if not alert_checking.is_running():
        alert_checking.start()


@bot.event
async def on_message(message):
    global coin_checking_time, list_update_time
    if message.author == bot.user:
        return

    content = message.content.strip()
    lower_content = content.lower()
    channel = bot.get_channel(channel_id)

    if lower_content in ("!open", "！open"):
        if not coins_checking.is_running() or not list_update.is_running() or not alert_checking.is_running():
            if not coins_checking.is_running():
                coins_checking.start()
            if not list_update.is_running():
                list_update.start()
            if not alert_checking.is_running():
                alert_checking.start()
            await message.channel.send("▶️ 已啟動定時貨幣報價、表單刷新與價格提醒。")
        else:
            await message.channel.send("⚠️ 定時任務已經在執行中了。")

    elif lower_content in ("!close", "！close"):
        if coins_checking.is_running() or list_update.is_running() or alert_checking.is_running():
            if coins_checking.is_running():
                coins_checking.cancel()
            if list_update.is_running():
                list_update.cancel()
            if alert_checking.is_running():
                alert_checking.cancel()
            await message.channel.send("🛑 已關閉定時貨幣報價、表單刷新與價格提醒。")
        else:
            await message.channel.send("⚠️ 定時任務目前未啟動。")

    elif lower_content in ("!表", "！表", "!list", "！list"):
        coins, alerts = await load_watchlist(channel)
        await watchlist_result(coins, alerts)

    elif lower_content.startswith(("!add ", "！add ")):
        parts = content.split()
        coins, alerts = await load_watchlist(channel)
        updated = False

        async with aiohttp.ClientSession() as session:
            for raw_target in parts[1:]:
                target = raw_target.strip().upper()
                if target in coins:
                    await message.channel.send(f"⚠️ **{target}** 已經在追蹤清單裡了。")
                    continue

                url = f"https://api.binance.com/api/v3/ticker/price?symbol={target}USDT"
                async with session.get(url) as resp:
                    if resp.status == 200:
                        await message.channel.send(f"✅ 找到 **{target}USDT**，已確認為有效貨幣！")
                        coins.append(target)
                        updated = True
                    else:
                        await message.channel.send(f"❌ 找不到 **{target}USDT**，請確認幣種縮寫是否正確。")

        if updated:
            await watchlist_result(coins, alerts)

    elif lower_content.startswith(("!del ", "！del ")):
        parts = content.split()
        coins, alerts = await load_watchlist(channel)
        updated = False

        for raw_target in parts[1:]:
            target = raw_target.strip().upper()
            if target in coins:
                coins.remove(target)
                await message.channel.send(f"🗑️ 已將 **{target}** 從追蹤清單移除！")
                updated = True
            else:
                await message.channel.send(f"⚠️ 追蹤清單中沒有 **{target}**。")

        if updated:
            await watchlist_result(coins, alerts)

    elif lower_content.startswith(("!set ", "！set ")):
        parts = content.split()
        if len(parts) < 3:
            await message.channel.send("⚠️ 格式錯誤，請輸入例如：`!set BTC 61000`")
            return

        target_coin = parts[1].strip().upper()
        try:
            target_price = float(parts[2].strip())
            if target_price <= 0:
                raise ValueError
        except ValueError:
            await message.channel.send("⚠️ 請提供大於 0 的有效目標價格，例如：`!set BTC 61000`")
            return

        url = f"https://api.binance.com/api/v3/ticker/price?symbol={target_coin}USDT"
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    await message.channel.send(f"❌ 找不到 **{target_coin}USDT**，請確認幣種縮寫是否正確。")
                    return

                data = await resp.json()
                current_price = float(data["price"])

        if target_price >= current_price:
            op = ">="
            action_text = "突破"
        else:
            op = "<="
            action_text = "跌破"

        coins, alerts = await load_watchlist(channel)
        alerts = [a for a in alerts if not (a["coin"] == target_coin and a["user_id"] == message.author.id)]
        alerts.append({
            "coin": target_coin,
            "op": op,
            "price": target_price,
            "user_id": message.author.id
        })

        cur_str = f"{current_price:,.2f}" if current_price >= 1 else f"{current_price:,.6f}".rstrip("0").rstrip(".")
        await message.channel.send(
            f"🔔 已為 {message.author.mention} 設定 **{target_coin}/USDT** 價格提醒：\n"
            f"當價格 **{action_text}** `{target_price:g} USDT` 時將通知您（目前價格：`{cur_str} USDT`）。"
        )
        await watchlist_result(coins, alerts)

    elif lower_content.startswith(("!delset ", "！delset ")):
        parts = content.split()
        if len(parts) < 2:
            await message.channel.send("⚠️ 請指定要取消提醒的貨幣，例如：`!delset BTC` 或 `!delset all`")
            return

        target_coin = parts[1].strip().upper()
        coins, alerts = await load_watchlist(channel)
        old_len = len(alerts)

        if target_coin == "ALL":
            alerts = [a for a in alerts if a["user_id"] != message.author.id]
        else:
            alerts = [a for a in alerts if not (a["coin"] == target_coin and a["user_id"] == message.author.id)]

        if len(alerts) < old_len:
            await message.channel.send(f"🗑️ 已取消您的 **{target_coin}** 價格提醒。")
            await watchlist_result(coins, alerts)
        else:
            await message.channel.send(f"⚠️ 您目前沒有設定 **{target_coin}** 的價格提醒。")

    elif lower_content.startswith(("!cointime ", "！cointime ")):
        parts = content.split()
        if len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) > 0:
            coins, alerts = await load_watchlist(channel)
            coin_checking_time = int(parts[1])
            coins_checking.change_interval(minutes=coin_checking_time)
            await message.channel.send(f"⏱️ 已將貨幣更新時間設定為 {coin_checking_time} 分鐘。")
            await watchlist_result(coins, alerts)
        else:
            await message.channel.send("⚠️ 請提供大於 0 的有效數字，例如：`!cointime 15`")

    elif lower_content.startswith(("!listtime ", "！listtime ")):
        parts = content.split()
        if len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) > 0:
            coins, alerts = await load_watchlist(channel)
            list_update_time = int(parts[1])
            list_update.change_interval(hours=list_update_time)
            await message.channel.send(f"⏱️ 已將表單刷新時間設定為 {list_update_time} 小時。")
            await watchlist_result(coins, alerts)
        else:
            await message.channel.send("⚠️ 請提供大於 0 的有效數字，例如：`!listtime 1`")

    elif lower_content in ("!help", "！help"):
        help_text = "\n".join([
            "📋 **指令列表：**",
            "`!add <貨幣>` - 新增貨幣到追蹤清單（可空白分隔多個）",
            "`!del <貨幣>` - 從追蹤清單移除貨幣（可空白分隔多個）",
            "`!list` / `!表` - 查看目前追蹤清單、時間與價格提醒",
            "`!set <貨幣> <價格>` - 設定到價提醒（例如：`!set BTC 61000`）",
            "`!delset <貨幣>` - 取消指定貨幣的提醒（輸入 `all` 可清除全部）",
            "`!open` - 啟動定時貨幣報價、表單刷新與價格提醒",
            "`!close` - 關閉定時貨幣報價、表單刷新與價格提醒",
            "`!cointime <分鐘>` - 設定貨幣更新時間",
            "`!listtime <小時>` - 設定表單刷新時間",
        ])
        await message.channel.send(help_text)

    await bot.process_commands(message)


async def load_watchlist(channel):
    global coin_checking_time, list_update_time
    coins = []
    alerts = []

    async for msg in channel.history(limit=None):
        if "這是目前讀取的貨幣" in msg.content and "以上" in msg.content:
            section = None
            for line in msg.content.splitlines():
                text = line.strip()
                if not text:
                    continue

                if text == "這是目前讀取的貨幣":
                    section = "coins"
                    continue
                if text == "以上":
                    section = "settings"
                    continue
                if text in ("價格提醒:", "價格提醒："):
                    section = "alerts"
                    continue

                if section == "coins":
                    coins.append(text.upper())
                elif section == "settings":
                    word = text.split()
                    if len(word) >= 2 and word[1].isdigit():
                        if word[0] in ("表單刷新時間:", "表單刷新時間："):
                            list_update_time = int(word[1])
                        elif word[0] in ("貨幣更新時間:", "貨幣更新時間："):
                            coin_checking_time = int(word[1])
                elif section == "alerts":
                    word = text.split()
                    if len(word) >= 4 and word[1] in (">=", "<="):
                        try:
                            user_id = int(word[3].strip("<@!>"))
                            alerts.append({
                                "coin": word[0].upper(),
                                "op": word[1],
                                "price": float(word[2]),
                                "user_id": user_id
                            })
                        except ValueError:
                            continue
            break

    return coins, alerts


async def watchlist_result(coins, alerts=None):
    alerts = alerts or []
    channel = bot.get_channel(channel_id)
    lines = ["這是目前讀取的貨幣"]
    if coins:
        lines.extend(coins)
    lines.extend([
        "以上",
        f"表單刷新時間: {list_update_time} 小時",
        f"貨幣更新時間: {coin_checking_time} 分鐘",
    ])
    if alerts:
        lines.append("價格提醒:")
        for a in alerts:
            lines.append(f"{a['coin']} {a['op']} {a['price']:g} <@{a['user_id']}>")
    if not coins:
        lines.append("（目前沒有讀取的貨幣）")

    await channel.send("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())


# 1. 定時表單刷新
@tasks.loop(hours=list_update_time)
async def list_update():
    channel = bot.get_channel(channel_id)
    coins, alerts = await load_watchlist(channel)
    await watchlist_result(coins, alerts)


# 2. 定時貨幣報價（僅負責報價，不含提醒判斷）
@tasks.loop(minutes=coin_checking_time)
async def coins_checking():
    channel = bot.get_channel(channel_id)
    coins, _ = await load_watchlist(channel)
    if not coins:
        return

    now_tpe = datetime.now(ZoneInfo("Asia/Taipei"))
    url = "https://api.binance.com/api/v3/ticker/price"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status == 200:
                data = await resp.json()
                price_dict = {item["symbol"]: float(item["price"]) for item in data}

                result_lines = [
                    f"目前台灣時間：{now_tpe:%Y-%m-%d %H:%M:%S}",
                    "📊 **目前追蹤貨幣報價**"
                ]
                for coin in coins:
                    symbol = f"{coin}USDT"
                    price = price_dict.get(symbol)
                    if price is not None:
                        price_str = f"{price:,.2f}" if price >= 1 else f"{price:,.6f}".rstrip("0").rstrip(".")
                        result_lines.append(f"• **{coin}**: `{price_str} USDT`")
                    else:
                        result_lines.append(f"• **{coin}**: 無法取得價格")

                await channel.send("\n".join(result_lines))


# 3. 獨立價格提醒檢查（高頻率檢查 !set 設定的目標價）
@tasks.loop(seconds=alert_checking_time)
async def alert_checking():
    channel = bot.get_channel(channel_id)
    coins, alerts = await load_watchlist(channel)
    if not alerts:
        return

    url = "https://api.binance.com/api/v3/ticker/price"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status == 200:
                data = await resp.json()
                price_dict = {item["symbol"]: float(item["price"]) for item in data}

                remaining_alerts = []
                triggered = False
                for a in alerts:
                    symbol = f"{a['coin']}USDT"
                    price = price_dict.get(symbol)
                    if price is None:
                        remaining_alerts.append(a)
                        continue

                    hit = (a["op"] == ">=" and price >= a["price"]) or (a["op"] == "<=" and price <= a["price"])
                    if hit:
                        triggered = True
                        action_text = "突破" if a["op"] == ">=" else "跌破"
                        price_str = f"{price:,.2f}" if price >= 1 else f"{price:,.6f}".rstrip("0").rstrip(".")
                        await channel.send(
                            f"🚨 <@{a['user_id']}> **價格提醒觸發！**\n"
                            f"**{a['coin']}/USDT** 目前價格 `{price_str} USDT` 已**{action_text}**您設定的目標價 `{a['price']:g} USDT`！"
                        )
                    else:
                        remaining_alerts.append(a)

                if triggered:
                    await watchlist_result(coins, remaining_alerts)


bot.run(TOKEN, log_handler=handler, log_level=logging.DEBUG)