import logging
import sqlite3
import math
import time
import json
import os
from datetime import datetime
from io import BytesIO

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove,
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes,
)
from telegram.error import BadRequest

from staticmap import StaticMap, Line, CircleMarker

TOKEN = os.getenv("BOT_TOKEN", "YOUR_TOKEN_HERE")
DB_PATH = os.getenv("DB_PATH", "rides.db")

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
#  DATABASE
# ─────────────────────────────────────────────────────────────────────────────

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS rides (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL,
            started_at  TEXT    NOT NULL,
            ended_at    TEXT,
            distance_km REAL    DEFAULT 0,
            duration_sec INTEGER DEFAULT 0,
            max_speed   REAL    DEFAULT 0,
            avg_speed   REAL    DEFAULT 0,
            points      TEXT
        )
    """)
    conn.commit()
    conn.close()


def db_save_ride(user_id, started_at, ended_at,
                 distance_km, duration_sec, max_speed, avg_speed, points):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        INSERT INTO rides
            (user_id, started_at, ended_at, distance_km, duration_sec, max_speed, avg_speed, points)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (user_id, started_at, ended_at,
          round(distance_km, 4), int(duration_sec),
          round(max_speed, 2), round(avg_speed, 2),
          json.dumps(points)))
    ride_id = c.lastrowid
    conn.commit()
    conn.close()
    return ride_id


def db_get_rides(user_id, limit=15):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        SELECT id, started_at, ended_at, distance_km, duration_sec, max_speed, avg_speed
        FROM rides WHERE user_id = ?
        ORDER BY id DESC LIMIT ?
    """, (user_id, limit))
    rows = c.fetchall()
    conn.close()
    return rows


def db_get_ride(ride_id, user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM rides WHERE id = ? AND user_id = ?", (ride_id, user_id))
    row = c.fetchone()
    conn.close()
    if not row:
        return None
    return {
        "id": row[0], "user_id": row[1],
        "started_at": row[2], "ended_at": row[3],
        "distance_km": row[4], "duration_sec": row[5],
        "max_speed": row[6], "avg_speed": row[7],
        "points": json.loads(row[8]) if row[8] else [],
    }


def db_get_total_stats(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        SELECT COUNT(*), COALESCE(SUM(distance_km),0), COALESCE(SUM(duration_sec),0),
               COALESCE(MAX(max_speed),0)
        FROM rides WHERE user_id = ?
    """, (user_id,))
    row = c.fetchone()
    conn.close()
    return row  # count, total_dist, total_dur, all_time_max_speed


# ─────────────────────────────────────────────────────────────────────────────
#  MATH / FORMAT HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def haversine(lat1, lon1, lat2, lon2) -> float:
    R = 6371.0
    φ1, φ2 = math.radians(lat1), math.radians(lat2)
    dφ = math.radians(lat2 - lat1)
    dλ = math.radians(lon2 - lon1)
    a = math.sin(dφ / 2) ** 2 + math.cos(φ1) * math.cos(φ2) * math.sin(dλ / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def fmt_dur(seconds: int) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h:
        return f"{h}ч {m:02d}м {s:02d}с"
    return f"{m}м {s:02d}с"


def fmt_dist(km: float) -> str:
    if km < 1:
        return f"{km * 1000:.0f} м"
    return f"{km:.2f} км"


def calc_stats(points: list) -> tuple:
    """Returns (distance_km, max_speed_kmh, avg_speed_kmh)"""
    if len(points) < 2:
        return 0.0, 0.0, 0.0
    total = sum(
        haversine(points[i-1][0], points[i-1][1], points[i][0], points[i][1])
        for i in range(1, len(points))
    )
    speeds = [p[3] for p in points if p[3] and p[3] > 0]
    max_spd = max(speeds) if speeds else 0.0
    duration = points[-1][2] - points[0][2]
    avg_spd = (total / (duration / 3600)) if duration > 0 else 0.0
    return total, min(max_spd, 120.0), min(avg_spd, 120.0)  # sanity cap


def speed_bar(speed: float, max_val: float = 40.0) -> str:
    """Visual ASCII speed bar"""
    pct = min(speed / max_val, 1.0)
    filled = int(pct * 10)
    bar = "█" * filled + "░" * (10 - filled)
    return f"[{bar}]"


# ─────────────────────────────────────────────────────────────────────────────
#  MAP RENDERING
# ─────────────────────────────────────────────────────────────────────────────

def render_map(points: list, width: int = 900, height: int = 640) -> BytesIO | None:
    if len(points) < 2:
        return None
    try:
        m = StaticMap(width, height,
                      url_template="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                      padding_x=30, padding_y=30)

        coords = [(p[1], p[0]) for p in points]  # (lon, lat) for staticmap

        # Route line (semi-transparent orange)
        m.add_line(Line(coords, "#FF6B35", 5))
        # Thinner highlight
        m.add_line(Line(coords, "#FFD700", 2))

        # Start marker — green circle
        m.add_marker(CircleMarker(coords[0],  "#00C851", 16))
        m.add_marker(CircleMarker(coords[0],  "#FFFFFF",  8))
        # Finish marker — red circle
        m.add_marker(CircleMarker(coords[-1], "#FF4444", 16))
        m.add_marker(CircleMarker(coords[-1], "#FFFFFF",  8))

        img = m.render(zoom=None)          # auto zoom
        buf = BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return buf
    except Exception as exc:
        logger.error("Map render error: %s", exc)
        return None


# ─────────────────────────────────────────────────────────────────────────────
#  TEXT BUILDERS
# ─────────────────────────────────────────────────────────────────────────────

def text_live(points: list, started_ts: float) -> str:
    if not points:
        return (
            "📡 *Ожидание геолокации…*\n\n"
            "Поделись *живой геолокацией* через кнопку внизу.\n"
            "_Прикрепить → Геопозиция → Транслировать_"
        )

    dist, max_spd, avg_spd = calc_stats(points)
    elapsed = int(time.time() - started_ts)
    cur_spd = points[-1][3] or 0.0
    bar = speed_bar(cur_spd)

    return (
        "🚴 *Поездка идёт* — обновляется автоматически\n"
        "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄\n"
        f"📏  Расстояние      `{fmt_dist(dist)}`\n"
        f"⏱   Время            `{fmt_dur(elapsed)}`\n"
        f"💨  Скорость         `{cur_spd:.1f} км/ч`\n"
        f"       {bar}\n"
        f"🚀  Макс. скорость  `{max_spd:.1f} км/ч`\n"
        f"📊  Средняя скор.   `{avg_spd:.1f} км/ч`\n"
        f"📍  GPS точек        `{len(points)}`\n"
        "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄"
    )


def text_summary(r: dict) -> str:
    started = datetime.fromisoformat(r["started_at"])
    ended   = datetime.fromisoformat(r["ended_at"])
    n_pts   = len(r["points"])

    # Pace (min/km)
    pace_str = "—"
    if r["avg_speed"] and r["avg_speed"] > 0:
        pace_min = 60 / r["avg_speed"]
        pace_str = f"{int(pace_min)}:{int((pace_min % 1) * 60):02d} мин/км"

    return (
        "🏁 *Поездка завершена!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📅  Дата                `{started.strftime('%d.%m.%Y')}`\n"
        f"🕐  Начало              `{started.strftime('%H:%M:%S')}`\n"
        f"🕑  Конец               `{ended.strftime('%H:%M:%S')}`\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱   Длительность     `{fmt_dur(r['duration_sec'])}`\n"
        f"📏  Расстояние       `{fmt_dist(r['distance_km'])}`\n"
        f"🚀  Макс. скорость  `{r['max_speed']:.1f} км/ч`\n"
        f"📊  Ср. скорость      `{r['avg_speed']:.1f} км/ч`\n"
        f"🏃  Темп                `{pace_str}`\n"
        f"📍  GPS точек          `{n_pts}`\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )


def text_history_item(r: tuple) -> str:
    """One-line label for history list button."""
    rid, started, ended, dist, dur, max_spd, avg_spd = r
    dt = datetime.fromisoformat(started)
    return f"🚴 {dt.strftime('%d.%m %H:%M')}  ·  {fmt_dist(dist)}  ·  {fmt_dur(int(dur or 0))}"


# ─────────────────────────────────────────────────────────────────────────────
#  KEYBOARDS
# ─────────────────────────────────────────────────────────────────────────────

def kb_main():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚴 Начать поездку",    callback_data="start_ride")],
        [InlineKeyboardButton("📋 История поездок",  callback_data="history"),
         InlineKeyboardButton("🏆 Статистика",       callback_data="total_stats")],
        [InlineKeyboardButton("ℹ️ Как пользоваться", callback_data="help")],
    ])


def kb_riding():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛑 Завершить поездку", callback_data="stop_ride")],
    ])


def kb_after_ride():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚴 Новая поездка",    callback_data="start_ride")],
        [InlineKeyboardButton("📋 История",          callback_data="history"),
         InlineKeyboardButton("🏠 Меню",             callback_data="main_menu")],
    ])


def kb_history(rides: list):
    buttons = [
        [InlineKeyboardButton(text_history_item(r), callback_data=f"ride_{r[0]}")]
        for r in rides
    ]
    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data="main_menu")])
    return InlineKeyboardMarkup(buttons)


def kb_ride_detail(ride_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🗺 Показать карту",   callback_data=f"map_{ride_id}")],
        [InlineKeyboardButton("◀️ История",          callback_data="history"),
         InlineKeyboardButton("🏠 Меню",             callback_data="main_menu")],
    ])


def kb_back_history():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("◀️ История",  callback_data="history"),
         InlineKeyboardButton("🏠 Меню",     callback_data="main_menu")],
    ])


def kb_share_location():
    return ReplyKeyboardMarkup(
        [[KeyboardButton("📍 Поделиться геолокацией (живой)", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


# ─────────────────────────────────────────────────────────────────────────────
#  SESSION STORE  (in-memory; survives bot restarts only for active rides)
# ─────────────────────────────────────────────────────────────────────────────

# user_id -> {active, points, started_at, chat_id, stats_msg_id}
sessions: dict = {}


# ─────────────────────────────────────────────────────────────────────────────
#  HANDLERS
# ─────────────────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name = update.effective_user.first_name
    await update.message.reply_text(
        f"👋 Привет, *{name}*!\n\n"
        "Я *Велотрекер* — твой GPS-компаньон 🚴\n\n"
        "Отслеживаю маршрут, считаю скорость и дистанцию, "
        "рисую карту поездки и сохраняю историю.\n\n"
        "Выбери действие:",
        parse_mode="Markdown",
        reply_markup=kb_main(),
    )


async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid  = q.from_user.id
    data = q.data
    chat = q.message.chat_id

    # ── Main menu ──────────────────────────────────────────────────────────
    if data == "main_menu":
        await safe_edit(q,
            "🚴 *Велотрекер*\n\nВыбери действие:",
            kb_main(),
        )

    # ── Help ───────────────────────────────────────────────────────────────
    elif data == "help":
        await safe_edit(q,
            "ℹ️ *Как пользоваться*\n\n"
            "1⃣ Нажми *Начать поездку*\n"
            "2⃣ Нажми кнопку *Поделиться геолокацией* внизу\n"
            "   _(выбери «Транслировать» — живая геолокация)_\n"
            "3⃣ Наблюдай за статистикой в реальном времени 📊\n"
            "4⃣ По окончании нажми *Завершить поездку* 🛑\n"
            "5⃣ Получи карту маршрута и итоги 🗺\n\n"
            "Все предыдущие поездки доступны в *Истории*.",
            InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="main_menu")]]),
        )

    # ── Total stats ────────────────────────────────────────────────────────
    elif data == "total_stats":
        cnt, tot_dist, tot_dur, best_spd = db_get_total_stats(uid)
        if not cnt:
            await safe_edit(q,
                "🏆 *Общая статистика*\n\nПока нет ни одной поездки.",
                InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="main_menu")]]),
            )
            return
        await safe_edit(q,
            "🏆 *Общая статистика*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🚴  Поездок всего       `{cnt}`\n"
            f"📏  Общий километраж  `{fmt_dist(tot_dist)}`\n"
            f"⏱   Общее время         `{fmt_dur(int(tot_dur))}`\n"
            f"🚀  Лучшая скорость   `{best_spd:.1f} км/ч`\n"
            "━━━━━━━━━━━━━━━━━━━━━━",
            InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="main_menu")]]),
        )

    # ── Start ride ─────────────────────────────────────────────────────────
    elif data == "start_ride":
        sess = sessions.get(uid)
        if sess and sess.get("active"):
            await safe_edit(q,
                "⚠️ Поездка уже идёт!\nНажми *Завершить* чтобы остановить.",
                kb_riding(),
            )
            return

        sessions[uid] = {
            "active": True,
            "points": [],
            "started_at": time.time(),
            "chat_id": chat,
            "stats_msg_id": None,
        }

        # Edit the menu message into a "started" notice
        await safe_edit(q,
            "✅ *Поездка началась!*\n\n"
            "📍 Поделись *живой геолокацией* через кнопку ниже.\n"
            "_Прикрепить → Геопозиция → Транслировать_",
            None,
        )

        # Persistent stats card
        stats_msg = await ctx.bot.send_message(
            chat_id=chat,
            text=text_live([], sessions[uid]["started_at"]),
            parse_mode="Markdown",
            reply_markup=kb_riding(),
        )
        sessions[uid]["stats_msg_id"] = stats_msg.message_id

        # Location button
        await ctx.bot.send_message(
            chat_id=chat,
            text="👇 Нажми для геолокации:",
            reply_markup=kb_share_location(),
        )

    # ── Stop ride ──────────────────────────────────────────────────────────
    elif data == "stop_ride":
        await finish_ride(ctx, uid)

    # ── History list ───────────────────────────────────────────────────────
    elif data == "history":
        rides = db_get_rides(uid)
        if not rides:
            await safe_edit(q,
                "📋 *История поездок*\n\nПока нет ни одной поездки.\nНачни первую прямо сейчас! 🚴",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("🚴 Начать поездку", callback_data="start_ride")],
                    [InlineKeyboardButton("◀️ Назад",           callback_data="main_menu")],
                ]),
            )
            return
        await safe_edit(q,
            f"📋 *История поездок* — {len(rides)} шт.\n\nНажми на любую для подробностей:",
            kb_history(rides),
        )

    # ── Single ride detail ─────────────────────────────────────────────────
    elif data.startswith("ride_"):
        ride_id = int(data.split("_")[1])
        ride = db_get_ride(ride_id, uid)
        if not ride:
            await q.answer("Поездка не найдена", show_alert=True)
            return
        await safe_edit(q, text_summary(ride), kb_ride_detail(ride_id))

    # ── Map for a historical ride ──────────────────────────────────────────
    elif data.startswith("map_"):
        ride_id = int(data.split("_")[1])
        ride = db_get_ride(ride_id, uid)
        if not ride or len(ride["points"]) < 2:
            await q.answer("Недостаточно GPS-точек для карты", show_alert=True)
            return
        await q.answer("Рисую карту…")
        buf = render_map(ride["points"])
        if buf:
            await ctx.bot.send_photo(
                chat_id=chat,
                photo=buf,
                caption=f"🗺 Маршрут  #{ride_id}  ·  {fmt_dist(ride['distance_km'])}",
                reply_markup=kb_back_history(),
            )
        else:
            await ctx.bot.send_message(
                chat_id=chat,
                text="❌ Не удалось нарисовать карту (проблема с тайлами).",
                reply_markup=kb_back_history(),
            )


async def on_location(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid  = update.effective_user.id
    sess = sessions.get(uid)

    if not sess or not sess.get("active"):
        return

    # Live location comes via edited_message, one-time via message — handle both
    msg = update.effective_message
    if not msg or not msg.location:
        return

    loc = msg.location
    lat, lon = loc.latitude, loc.longitude
    ts   = time.time()

    # Telegram doesn't expose speed in PTB — calculate from haversine diff
    speed_kmh = None
    pts = sess["points"]
    if pts:
        last = pts[-1]
        dt   = ts - last[2]
        if 0 < dt < 60:                        # ignore gaps > 1 min
            d = haversine(last[0], last[1], lat, lon)
            speed_kmh = d / (dt / 3600)

    sess["points"].append((lat, lon, ts, round(speed_kmh or 0, 2)))

    # Update live stats card
    mid = sess.get("stats_msg_id")
    if mid:
        try:
            await ctx.bot.edit_message_text(
                chat_id=sess["chat_id"],
                message_id=mid,
                text=text_live(sess["points"], sess["started_at"]),
                parse_mode="Markdown",
                reply_markup=kb_riding(),
            )
        except BadRequest:
            pass   # "Message is not modified" — safe to ignore


# ─────────────────────────────────────────────────────────────────────────────
#  FINISH RIDE  (called from callback or fallback)
# ─────────────────────────────────────────────────────────────────────────────

async def finish_ride(ctx: ContextTypes.DEFAULT_TYPE, uid: int):
    sess = sessions.pop(uid, None)
    if not sess:
        return

    sess["active"] = False
    points   = sess["points"]
    chat     = sess["chat_id"]
    now      = time.time()
    duration = int(now - sess["started_at"])

    dist, max_spd, avg_spd = calc_stats(points) if len(points) >= 2 else (0, 0, 0)
    started_dt = datetime.fromtimestamp(sess["started_at"]).isoformat()
    ended_dt   = datetime.fromtimestamp(now).isoformat()

    ride_id = db_save_ride(
        uid, started_dt, ended_dt,
        dist, duration, max_spd, avg_spd, points,
    )
    ride = db_get_ride(ride_id, uid)

    # Remove live-location keyboard
    await ctx.bot.send_message(
        chat_id=chat,
        text="✅ Геолокация остановлена",
        reply_markup=ReplyKeyboardRemove(),
    )

    summary = text_summary(ride)

    if len(points) >= 2:
        buf = render_map(points)
        if buf:
            await ctx.bot.send_photo(
                chat_id=chat,
                photo=buf,
                caption=summary,
                parse_mode="Markdown",
                reply_markup=kb_after_ride(),
            )
            return

    # Fallback — no map
    await ctx.bot.send_message(
        chat_id=chat,
        text=summary + "\n\n_Карта недоступна — мало GPS-точек_",
        parse_mode="Markdown",
        reply_markup=kb_after_ride(),
    )


# ─────────────────────────────────────────────────────────────────────────────
#  UTILS
# ─────────────────────────────────────────────────────────────────────────────

async def safe_edit(query, text: str | None, markup):
    try:
        if text:
            await query.edit_message_text(
                text,
                parse_mode="Markdown",
                reply_markup=markup,
            )
        else:
            await query.edit_message_reply_markup(reply_markup=markup)
    except BadRequest:
        pass


# ─────────────────────────────────────────────────────────────────────────────
#  ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def main():
    init_db()
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.LOCATION, on_location))

    logger.info("🚴 Велотрекер запущен!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
