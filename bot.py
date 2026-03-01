"""
Crypto Arbitrage Scanner — Telegram Bot
Сканирует Binance, Bybit, OKX, KuCoin и находит спреды между ценами.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import aiohttp
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

# ─── Config ───────────────────────────────────────────────────────────────────
BOT_TOKEN = "YOUR_TELEGRAM_BOT_TOKEN"  # <-- вставь свой токен от @BotFather

MIN_SPREAD_PERCENT = 0.3   # минимальный спред для отображения (%)
TOP_N = 30                  # сколько лучших спредов показывать
SCAN_INTERVAL = 60          # интервал авто-сканирования (секунды)
REQUEST_TIMEOUT = 15        # таймаут запросов к биржам

# ─── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# ─── Data ─────────────────────────────────────────────────────────────────────
@dataclass
class TickerPrice:
    symbol: str        # например "BTC/USDT"
    exchange: str      # название биржи
    bid: float         # лучшая цена покупки
    ask: float         # лучшая цена продажи

@dataclass
class ArbitrageOpportunity:
    symbol: str
    buy_exchange: str
    buy_price: float
    sell_exchange: str
    sell_price: float
    spread_pct: float

# ─── Exchange Fetchers ────────────────────────────────────────────────────────

def normalize_symbol(raw: str) -> str:
    """Приведение символов к общему формату БАЗОВАЯ/КОТИРОВОЧНАЯ."""
    s = raw.upper().replace("-", "/").replace("_", "/")
    if "/" not in s:
        # Binance-стиль: BTCUSDT → BTC/USDT
        for quote in ("USDT", "USDC", "BUSD", "BTC", "ETH", "BNB", "DAI", "TUSD", "FDUSD"):
            if s.endswith(quote) and len(s) > len(quote):
                return s[: -len(quote)] + "/" + quote
    return s


async def fetch_binance(session: aiohttp.ClientSession) -> list[TickerPrice]:
    """Binance — GET /api/v3/ticker/bookTicker (bid/ask для всех пар)."""
    url = "https://api.binance.com/api/v3/ticker/bookTicker"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as r:
            data = await r.json()
        result = []
        for t in data:
            try:
                bid, ask = float(t["bidPrice"]), float(t["askPrice"])
                if bid > 0 and ask > 0:
                    result.append(TickerPrice(
                        symbol=normalize_symbol(t["symbol"]),
                        exchange="Binance",
                        bid=bid, ask=ask,
                    ))
            except (ValueError, KeyError):
                continue
        logger.info(f"Binance: загружено {len(result)} пар")
        return result
    except Exception as e:
        logger.error(f"Binance error: {e}")
        return []


async def fetch_bybit(session: aiohttp.ClientSession) -> list[TickerPrice]:
    """Bybit — GET /v5/market/tickers?category=spot."""
    url = "https://api.bybit.com/v5/market/tickers?category=spot"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as r:
            data = await r.json()
        result = []
        for t in data.get("result", {}).get("list", []):
            try:
                bid = float(t["bid1Price"])
                ask = float(t["ask1Price"])
                if bid > 0 and ask > 0:
                    result.append(TickerPrice(
                        symbol=normalize_symbol(t["symbol"]),
                        exchange="Bybit",
                        bid=bid, ask=ask,
                    ))
            except (ValueError, KeyError):
                continue
        logger.info(f"Bybit: загружено {len(result)} пар")
        return result
    except Exception as e:
        logger.error(f"Bybit error: {e}")
        return []


async def fetch_okx(session: aiohttp.ClientSession) -> list[TickerPrice]:
    """OKX — GET /api/v5/market/tickers?instType=SPOT."""
    url = "https://www.okx.com/api/v5/market/tickers?instType=SPOT"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as r:
            data = await r.json()
        result = []
        for t in data.get("data", []):
            try:
                bid = float(t["bidPx"])
                ask = float(t["askPx"])
                if bid > 0 and ask > 0:
                    # OKX формат: BTC-USDT
                    result.append(TickerPrice(
                        symbol=normalize_symbol(t["instId"]),
                        exchange="OKX",
                        bid=bid, ask=ask,
                    ))
            except (ValueError, KeyError):
                continue
        logger.info(f"OKX: загружено {len(result)} пар")
        return result
    except Exception as e:
        logger.error(f"OKX error: {e}")
        return []


async def fetch_kucoin(session: aiohttp.ClientSession) -> list[TickerPrice]:
    """KuCoin — GET /api/v1/market/allTickers."""
    url = "https://api.kucoin.com/api/v1/market/allTickers"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as r:
            data = await r.json()
        result = []
        for t in data.get("data", {}).get("ticker", []):
            try:
                bid = float(t.get("buy", 0))
                ask = float(t.get("sell", 0))
                if bid > 0 and ask > 0:
                    # KuCoin формат: BTC-USDT
                    result.append(TickerPrice(
                        symbol=normalize_symbol(t["symbol"]),
                        exchange="KuCoin",
                        bid=bid, ask=ask,
                    ))
            except (ValueError, KeyError):
                continue
        logger.info(f"KuCoin: загружено {len(result)} пар")
        return result
    except Exception as e:
        logger.error(f"KuCoin error: {e}")
        return []


# ─── Arbitrage Engine ─────────────────────────────────────────────────────────

async def scan_all() -> list[ArbitrageOpportunity]:
    """Параллельно собираем данные со всех бирж и ищем спреды."""
    async with aiohttp.ClientSession() as session:
        results = await asyncio.gather(
            fetch_binance(session),
            fetch_bybit(session),
            fetch_okx(session),
            fetch_kucoin(session),
        )

    # Группируем по символу
    symbol_map: dict[str, list[TickerPrice]] = {}
    for exchange_tickers in results:
        for tp in exchange_tickers:
            symbol_map.setdefault(tp.symbol, []).append(tp)

    opportunities: list[ArbitrageOpportunity] = []

    for symbol, tickers in symbol_map.items():
        if len(tickers) < 2:
            continue

        # Для каждой пары бирж: купить по ask на одной, продать по bid на другой
        for i in range(len(tickers)):
            for j in range(len(tickers)):
                if i == j:
                    continue
                buy = tickers[i]   # покупаем тут (по ask)
                sell = tickers[j]  # продаём тут (по bid)
                if buy.ask <= 0:
                    continue
                spread_pct = ((sell.bid - buy.ask) / buy.ask) * 100
                if spread_pct >= MIN_SPREAD_PERCENT:
                    opportunities.append(ArbitrageOpportunity(
                        symbol=symbol,
                        buy_exchange=buy.exchange,
                        buy_price=buy.ask,
                        sell_exchange=sell.exchange,
                        sell_price=sell.bid,
                        spread_pct=round(spread_pct, 3),
                    ))

    opportunities.sort(key=lambda o: o.spread_pct, reverse=True)
    return opportunities[:TOP_N]


def format_opportunities(opps: list[ArbitrageOpportunity]) -> str:
    if not opps:
        return "😐 Арбитражных возможностей с минимальным спредом ≥ {:.1f}% не найдено.".format(
            MIN_SPREAD_PERCENT
        )

    lines = ["🔍 <b>Топ арбитражных спредов</b>\n"]
    for i, o in enumerate(opps, 1):
        emoji = "🟢" if o.spread_pct >= 1.0 else "🟡" if o.spread_pct >= 0.5 else "⚪"
        lines.append(
            f"{emoji} <b>{i}. {o.symbol}</b>\n"
            f"   Купить на <b>{o.buy_exchange}</b>: {o.buy_price:.8g}\n"
            f"   Продать на <b>{o.sell_exchange}</b>: {o.sell_price:.8g}\n"
            f"   📊 Спред: <b>{o.spread_pct:.3f}%</b>\n"
        )
    lines.append(
        f"\n⏱ Время: {time.strftime('%H:%M:%S')} UTC | "
        f"Мин. спред: {MIN_SPREAD_PERCENT}%"
    )
    return "\n".join(lines)


# ─── Telegram Handlers ────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 Сканировать сейчас", callback_data="scan")],
        [InlineKeyboardButton("⚙️ Настройки", callback_data="settings")],
        [InlineKeyboardButton("▶️ Авто-сканирование ON", callback_data="auto_on"),
         InlineKeyboardButton("⏹ OFF", callback_data="auto_off")],
    ])
    await update.message.reply_text(
        "🤖 <b>Crypto Arbitrage Scanner</b>\n\n"
        "Биржи: Binance, Bybit, OKX, KuCoin\n"
        "Режим: все доступные пары\n\n"
        "Нажми <b>Сканировать</b> или включи авто-режим.",
        parse_mode="HTML",
        reply_markup=kb,
    )


async def cmd_scan(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("⏳ Сканирую 4 биржи…")
    opps = await scan_all()
    await msg.edit_text(format_opportunities(opps), parse_mode="HTML")


async def cmd_set_spread(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    global MIN_SPREAD_PERCENT
    try:
        val = float(ctx.args[0])
        if 0 < val < 100:
            MIN_SPREAD_PERCENT = val
            await update.message.reply_text(f"✅ Мин. спред установлен: {val}%")
        else:
            await update.message.reply_text("❌ Введи число от 0 до 100.")
    except (IndexError, ValueError):
        await update.message.reply_text(
            f"Текущий мин. спред: <b>{MIN_SPREAD_PERCENT}%</b>\n"
            f"Использование: <code>/spread 0.5</code>",
            parse_mode="HTML",
        )


async def button_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    if q.data == "scan":
        await q.edit_message_text("⏳ Сканирую 4 биржи…")
        opps = await scan_all()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Обновить", callback_data="scan")],
        ])
        await q.edit_message_text(
            format_opportunities(opps), parse_mode="HTML", reply_markup=kb
        )

    elif q.data == "settings":
        await q.edit_message_text(
            "⚙️ <b>Настройки</b>\n\n"
            f"Мин. спред: <b>{MIN_SPREAD_PERCENT}%</b>\n"
            f"Топ результатов: <b>{TOP_N}</b>\n"
            f"Авто-интервал: <b>{SCAN_INTERVAL}с</b>\n\n"
            "Команды:\n"
            "<code>/spread 0.5</code> — изменить мин. спред\n"
            "<code>/top 20</code> — кол-во результатов\n"
            "<code>/interval 30</code> — интервал (сек)",
            parse_mode="HTML",
        )

    elif q.data == "auto_on":
        chat_id = q.message.chat_id
        if ctx.chat_data.get("auto_running"):
            await q.edit_message_text("⚠️ Авто-сканирование уже запущено.")
            return
        ctx.chat_data["auto_running"] = True
        await q.edit_message_text(
            f"▶️ Авто-сканирование включено (каждые {SCAN_INTERVAL}с).\n"
            "Отправь /stop для остановки."
        )
        asyncio.create_task(auto_scan_loop(chat_id, ctx))

    elif q.data == "auto_off":
        ctx.chat_data["auto_running"] = False
        await q.edit_message_text("⏹ Авто-сканирование остановлено.")


async def auto_scan_loop(chat_id: int, ctx: ContextTypes.DEFAULT_TYPE):
    """Фоновый цикл авто-сканирования."""
    while ctx.chat_data.get("auto_running"):
        try:
            opps = await scan_all()
            if opps:
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("⏹ Остановить", callback_data="auto_off")],
                ])
                await ctx.bot.send_message(
                    chat_id,
                    format_opportunities(opps),
                    parse_mode="HTML",
                    reply_markup=kb,
                )
        except Exception as e:
            logger.error(f"Auto-scan error: {e}")
        await asyncio.sleep(SCAN_INTERVAL)


async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.chat_data["auto_running"] = False
    await update.message.reply_text("⏹ Авто-сканирование остановлено.")


async def cmd_top(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    global TOP_N
    try:
        val = int(ctx.args[0])
        if 1 <= val <= 100:
            TOP_N = val
            await update.message.reply_text(f"✅ Показывать топ-{val} результатов.")
        else:
            await update.message.reply_text("❌ Введи число от 1 до 100.")
    except (IndexError, ValueError):
        await update.message.reply_text(
            f"Текущее значение: <b>{TOP_N}</b>\n"
            f"Использование: <code>/top 20</code>",
            parse_mode="HTML",
        )


async def cmd_interval(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    global SCAN_INTERVAL
    try:
        val = int(ctx.args[0])
        if 10 <= val <= 3600:
            SCAN_INTERVAL = val
            await update.message.reply_text(f"✅ Интервал: {val} сек.")
        else:
            await update.message.reply_text("❌ Введи число от 10 до 3600.")
    except (IndexError, ValueError):
        await update.message.reply_text(
            f"Текущий интервал: <b>{SCAN_INTERVAL}с</b>\n"
            f"Использование: <code>/interval 30</code>",
            parse_mode="HTML",
        )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 <b>Команды</b>\n\n"
        "/scan — сканировать прямо сейчас\n"
        "/spread 0.5 — мин. спред (%)\n"
        "/top 20 — кол-во результатов\n"
        "/interval 30 — интервал авто-скана (сек)\n"
        "/stop — остановить авто-сканирование\n"
        "/help — эта справка",
        parse_mode="HTML",
    )


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("scan", cmd_scan))
    app.add_handler(CommandHandler("spread", cmd_set_spread))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("interval", cmd_interval))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CallbackQueryHandler(button_handler))

    logger.info("🚀 Бот запущен!")
    app.run_polling()


if __name__ == "__main__":
    main()
