import os
import logging
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timezone

from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "arena_v3.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


# ---------------- DATABASE ----------------
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS players(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER UNIQUE NOT NULL,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tournaments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL CHECK(category IN ('SOLO','TEAM','MIXED')),
            format TEXT NOT NULL CHECK(format IN ('T5','T10','T20','T30')),
            team_size INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'Open',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS solo_entries(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            approved INTEGER NOT NULL DEFAULT 0,
            UNIQUE(tournament_id, player_id),
            FOREIGN KEY(tournament_id) REFERENCES tournaments(id),
            FOREIGN KEY(player_id) REFERENCES players(id)
        );
        CREATE TABLE IF NOT EXISTS teams(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            captain_player_id INTEGER NOT NULL,
            approved INTEGER NOT NULL DEFAULT 0,
            UNIQUE(tournament_id, name),
            FOREIGN KEY(tournament_id) REFERENCES tournaments(id),
            FOREIGN KEY(captain_player_id) REFERENCES players(id)
        );
        CREATE TABLE IF NOT EXISTS team_players(
            team_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            PRIMARY KEY(team_id, player_id),
            FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE,
            FOREIGN KEY(player_id) REFERENCES players(id)
        );
        CREATE TABLE IF NOT EXISTS matches(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            match_type TEXT NOT NULL CHECK(match_type IN ('SOLO','TEAM')),
            side1_id INTEGER NOT NULL,
            side2_id INTEGER NOT NULL,
            scheduled_at TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Scheduled',
            runs1 INTEGER DEFAULT 0,
            wickets1 INTEGER DEFAULT 0,
            balls1 INTEGER DEFAULT 0,
            runs2 INTEGER DEFAULT 0,
            wickets2 INTEGER DEFAULT 0,
            balls2 INTEGER DEFAULT 0,
            winner_id INTEGER,
            result_text TEXT DEFAULT '',
            FOREIGN KEY(tournament_id) REFERENCES tournaments(id)
        );
        CREATE TABLE IF NOT EXISTS challenges(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            challenger_player_id INTEGER NOT NULL,
            opponent_player_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            match_id INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE(tournament_id, challenger_player_id, opponent_player_id),
            FOREIGN KEY(tournament_id) REFERENCES tournaments(id),
            FOREIGN KEY(challenger_player_id) REFERENCES players(id),
            FOREIGN KEY(opponent_player_id) REFERENCES players(id),
            FOREIGN KEY(match_id) REFERENCES matches(id)
        );
        CREATE TABLE IF NOT EXISTS gif_settings(
            event_key TEXT PRIMARY KEY,
            file_id TEXT NOT NULL,
            updated_by INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS app_settings(
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL,
            updated_by INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS player_match_stats(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            innings INTEGER NOT NULL DEFAULT 1,
            runs INTEGER NOT NULL DEFAULT 0,
            balls INTEGER NOT NULL DEFAULT 0,
            fours INTEGER NOT NULL DEFAULT 0,
            sixes INTEGER NOT NULL DEFAULT 0,
            wickets INTEGER NOT NULL DEFAULT 0,
            runs_conceded INTEGER NOT NULL DEFAULT 0,
            balls_bowled INTEGER NOT NULL DEFAULT 0,
            catches INTEGER NOT NULL DEFAULT 0,
            UNIQUE(match_id, player_id, innings),
            FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE,
            FOREIGN KEY(player_id) REFERENCES players(id)
        );
        """)
        # V4 defaults are global and persistent across restarts.
        now = datetime.now(timezone.utc).isoformat()
        defaults = {
            "gif_scope": "global",
            "gif_permissions": "admin",
            "batting_timer_seconds": "60",
            "batting_timeout_rule": "wicket",
            "bowler_timer_seconds": "60",
            "bowler_timeout_penalty_runs": "6",
            "bowler_timeout_penalty_modes": "SOLO,TEAM",
            "bowler_timeout_action": "add_runs_to_batting_side",
        }
        for key, value in defaults.items():
            con.execute(
                "INSERT OR IGNORE INTO app_settings(setting_key,setting_value,updated_by,updated_at) VALUES(?,?,0,?)",
                (key, value, now)
            )


# ---------------- COMMON HELPERS ----------------
def is_admin(uid):
    return uid in ADMIN_IDS


GIF_EVENTS = {
    "0": "0 runs / dot ball", "1": "1 run", "2": "2 runs", "3": "3 runs",
    "4": "Four", "5": "Five runs", "6": "Six", "out": "Out",
    "batsman": "New batsman entry", "noball": "No-ball", "wide": "Wide",
    "wicket": "Wicket",
}


def get_app_setting(key, default=None):
    with db() as con:
        row = con.execute("SELECT setting_value FROM app_settings WHERE setting_key=?", (key,)).fetchone()
    return row["setting_value"] if row else default


def get_gif_file_id(event_key):
    with db() as con:
        row = con.execute("SELECT file_id FROM gif_settings WHERE event_key=?", (event_key,)).fetchone()
    return row["file_id"] if row else None


def get_player(con, telegram_id, name):
    row = con.execute("SELECT id FROM players WHERE telegram_id=?", (telegram_id,)).fetchone()
    if row:
        con.execute("UPDATE players SET name=? WHERE id=?", (name, row["id"]))
        return row["id"]
    cur = con.execute(
        "INSERT INTO players(telegram_id,name,created_at) VALUES(?,?,?)",
        (telegram_id, name, datetime.now(timezone.utc).isoformat())
    )
    return cur.lastrowid


def main_menu(uid):
    rows = [
        [KeyboardButton("🏆 Tournaments"), KeyboardButton("📝 Join Solo")],
        [KeyboardButton("👥 Register Team"), KeyboardButton("⚔️ Head-to-Head")],
        [KeyboardButton("📅 Fixtures"), KeyboardButton("🔴 Live Scorecard")],
        [KeyboardButton("📊 Points Table"), KeyboardButton("📈 My Stats")],
        [KeyboardButton("🏅 Leaderboard"), KeyboardButton("⭐ MVP Ranking")],
        [KeyboardButton("📋 Team Stats"), KeyboardButton("ℹ️ Help")]
    ]
    if is_admin(uid):
        rows.append([KeyboardButton("🛠 Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def admin_menu():
    return ReplyKeyboardMarkup([
        [KeyboardButton("📊 Dashboard"), KeyboardButton("➕ Create Tournament")],
        [KeyboardButton("✅ Approvals"), KeyboardButton("🎛 Tournament Control")],
        [KeyboardButton("📆 Create Match"), KeyboardButton("✍️ Update Innings")],
        [KeyboardButton("🧾 Add Player Stats"), KeyboardButton("📋 All Matches")],
        [KeyboardButton("👤 User Management"), KeyboardButton("📣 Broadcast")],
        [KeyboardButton("💾 Database Backup"), KeyboardButton("🤖 Bot Health")],
        [KeyboardButton("🔙 Main Menu")]
    ], resize_keyboard=True)


def tournament_rows():
    with db() as con:
        return con.execute("SELECT * FROM tournaments ORDER BY id DESC").fetchall()


def tournament_summary():
    rows = tournament_rows()
    if not rows:
        return "No tournaments created yet."
    return "\n".join(
        f"#{r['id']} {r['name']} | {r['category']} | {r['format']} | "
        f"Squad size: {r['team_size']} | {r['status']}" for r in rows
    )


def parse_overs(value):
    """Convert cricket overs notation (e.g. 19.4) to legal balls."""
    s = str(value).strip()
    if "." in s:
        whole, part = s.split(".", 1)
        if not whole.isdigit() or not part.isdigit():
            raise ValueError("Overs must look like 19.4")
        balls_in_over = int(part)
        if balls_in_over > 5:
            raise ValueError("Balls after decimal must be 0 to 5 (e.g. 19.4)")
        return int(whole) * 6 + balls_in_over
    if not s.isdigit():
        raise ValueError("Invalid overs")
    return int(s) * 6


def show_overs(balls):
    return f"{balls // 6}.{balls % 6}"


def nrr_for(team_runs, team_balls, opp_runs, opp_balls):
    if team_balls <= 0 or opp_balls <= 0:
        return 0.0
    return (team_runs * 6 / team_balls) - (opp_runs * 6 / opp_balls)


def get_side_name(con, match_type, side_id):
    if match_type == "TEAM":
        row = con.execute("SELECT name FROM teams WHERE id=?", (side_id,)).fetchone()
    else:
        row = con.execute("SELECT name FROM players WHERE id=?", (side_id,)).fetchone()
    return row["name"] if row else f"Unknown #{side_id}"


def standings(tournament_id):
    with db() as con:
        teams = con.execute(
            "SELECT id,name FROM teams WHERE tournament_id=? AND approved=1",
            (tournament_id,)
        ).fetchall()
        matches = con.execute(
            """SELECT * FROM matches WHERE tournament_id=? AND match_type='TEAM'
               AND status='Completed'""", (tournament_id,)
        ).fetchall()

    table = {
        t["id"]: {
            "name": t["name"], "p": 0, "w": 0, "l": 0, "t": 0, "pts": 0,
            "runs_for": 0, "balls_for": 0, "runs_against": 0, "balls_against": 0
        } for t in teams
    }
    for m in matches:
        a, b = m["side1_id"], m["side2_id"]
        if a not in table or b not in table:
            continue
        x, y = table[a], table[b]
        x["p"] += 1
        y["p"] += 1
        x["runs_for"] += m["runs1"]
        x["balls_for"] += m["balls1"]
        x["runs_against"] += m["runs2"]
        x["balls_against"] += m["balls2"]
        y["runs_for"] += m["runs2"]
        y["balls_for"] += m["balls2"]
        y["runs_against"] += m["runs1"]
        y["balls_against"] += m["balls1"]
        if m["winner_id"] == a:
            x["w"] += 1
            x["pts"] += 2
            y["l"] += 1
        elif m["winner_id"] == b:
            y["w"] += 1
            y["pts"] += 2
            x["l"] += 1
        else:
            x["t"] += 1
            y["t"] += 1
            x["pts"] += 1
            y["pts"] += 1

    for x in table.values():
        x["nrr"] = nrr_for(
            x["runs_for"], x["balls_for"], x["runs_against"], x["balls_against"]
        )
    return sorted(table.values(), key=lambda x: (-x["pts"], -x["nrr"], -x["w"], x["name"].lower()))


# ---------------- COMMANDS ----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    with db() as con:
        get_player(con, u.id, u.full_name)
    context.user_data.clear()
    await update.message.reply_text(
        "🏏 Welcome to Cricket Tournament Arena V3!\nChoose an option.",
        reply_markup=main_menu(u.id)
    )


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Your Telegram ID: {update.effective_user.id}")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("flow", None)
    context.user_data.pop("pending_gif_event", None)
    context.user_data.pop("pending_gif_chat", None)
    await update.message.reply_text("Action cancelled.", reply_markup=main_menu(update.effective_user.id))


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only.")
        return
    await update.message.reply_text("🛠 Admin panel", reply_markup=admin_menu())


async def gifsettings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ GIF settings are restricted to the Bot Owner / configured admins.")
        return
    with db() as con:
        rows = con.execute("SELECT event_key FROM gif_settings ORDER BY event_key").fetchall()
    configured = {r["event_key"] for r in rows}
    lines = [f"{'✅' if key in configured else '▫️'} {key}: {label}" for key, label in GIF_EVENTS.items()]
    await update.message.reply_text(
        "🎞 GLOBAL GIF SETTINGS (V4)\n"
        "Scope: GLOBAL — shared by every group\n"
        "Permissions: Bot Owner / configured admins only\n\n" + "\n".join(lines) +
        "\n\nSet: /setgif 6 — then send a GIF in this chat.\n"
        "View: /viewgifs\nReset one: /resetgifs 6\nReset all: /resetgifs all\n"
        "Timer: 60 seconds | Timeout: automatic wicket (V4 live-play engine required)."
    )


async def bowlerpolicy_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show the saved bowling deadline and mode-limited penalty policy."""
    seconds = int(get_app_setting("bowler_timer_seconds", "60"))
    penalty = int(get_app_setting("bowler_timeout_penalty_runs", "6"))
    modes = get_app_setting("bowler_timeout_penalty_modes", "SOLO,TEAM")
    await update.effective_message.reply_text(
        "🏏 BOWLER TIMER POLICY\n"
        f"Deadline: {seconds} seconds\n"
        f"If no delivery is submitted by the deadline: +{penalty} runs to the batting side\n"
        f"Penalty applies only to: {modes}\n"
        "Not applied to: 1v1 / other modes.\n\n"
        "Note: this V4.1 package stores the policy. Automatic live reminders and score penalties "
        "will activate when the ball-by-ball group/DM gameplay engine is connected."
    )


async def setgif_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /setgif 0|1|2|3|4|5|6|out|batsman|noball|wide|wicket")
        return
    event_key = context.args[0].lower()
    if event_key not in GIF_EVENTS:
        await update.message.reply_text("Unknown event. Use /gifsettings to see valid keys.")
        return
    context.user_data["pending_gif_event"] = event_key
    context.user_data["pending_gif_chat"] = update.effective_chat.id
    await update.message.reply_text(f"🎞 Send the GIF for: {GIF_EVENTS[event_key]}\nThis setting is global for all groups. Use /cancel to stop.")


async def handle_gif_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    event_key = context.user_data.get("pending_gif_event")
    target_chat = context.user_data.get("pending_gif_chat")
    if not event_key:
        return
    if not user or not is_admin(user.id):
        return
    if update.effective_chat.id != target_chat:
        await update.message.reply_text("Please send this GIF in the same chat where you used /setgif.")
        return
    animation = update.message.animation
    with db() as con:
        con.execute(
            "INSERT INTO gif_settings(event_key,file_id,updated_by,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(event_key) DO UPDATE SET file_id=excluded.file_id,updated_by=excluded.updated_by,updated_at=excluded.updated_at",
            (event_key, animation.file_id, user.id, datetime.now(timezone.utc).isoformat())
        )
    context.user_data.pop("pending_gif_event", None)
    context.user_data.pop("pending_gif_chat", None)
    await update.message.reply_text(f"✅ Saved global GIF for {GIF_EVENTS[event_key]}.")


async def viewgifs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only.")
        return
    with db() as con:
        rows = con.execute("SELECT event_key,file_id FROM gif_settings ORDER BY event_key").fetchall()
    if not rows:
        await update.message.reply_text("No GIFs configured. Use /gifsettings.")
        return
    for row in rows:
        await update.message.reply_animation(
            animation=row["file_id"], caption=f"{row['event_key']} — {GIF_EVENTS.get(row['event_key'], row['event_key'])}"
        )


async def resetgifs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only.")
        return
    target = context.args[0].lower() if context.args else "all"
    if target != "all" and target not in GIF_EVENTS:
        await update.message.reply_text("Usage: /resetgifs [0|1|2|3|4|5|6|out|batsman|noball|wide|wicket|all]")
        return
    with db() as con:
        if target == "all":
            con.execute("DELETE FROM gif_settings")
        else:
            con.execute("DELETE FROM gif_settings WHERE event_key=?", (target,))
    await update.message.reply_text("✅ Global GIF settings cleared." if target == "all" else f"✅ GIF cleared for {target}.")


# ---------------- DISPLAY FUNCTIONS ----------------
async def send_fixtures(update, live_only=False):
    with db() as con:
        if live_only:
            rows = con.execute("SELECT * FROM matches WHERE status='Live' ORDER BY id DESC").fetchall()
        else:
            rows = con.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 30").fetchall()
        lines = []
        for m in rows:
            a = get_side_name(con, m["match_type"], m["side1_id"])
            b = get_side_name(con, m["match_type"], m["side2_id"])
            t = con.execute("SELECT name,format FROM tournaments WHERE id=?", (m["tournament_id"],)).fetchone()
            lines.append(
                f"🏏 Match #{m['id']} | {t['name']} ({t['format']})\n"
                f"{a} vs {b}\n"
                f"{m['status']} | {m['scheduled_at']}\n"
                f"{m['runs1']}/{m['wickets1']} ({show_overs(m['balls1'])}) - "
                f"{m['runs2']}/{m['wickets2']} ({show_overs(m['balls2'])})"
            )
    await update.message.reply_text(
        "\n\n".join(lines) if lines else ("No live matches." if live_only else "No matches scheduled.")
    )


async def send_points(update, tournament_id):
    rows = standings(tournament_id)
    if not rows:
        await update.message.reply_text("No approved teams or completed matches yet.")
        return
    lines = ["📊 POINTS TABLE", "Team | P | W | L | T | Pts | NRR"]
    for r in rows:
        lines.append(f"{r['name']} | {r['p']} | {r['w']} | {r['l']} | {r['t']} | {r['pts']} | {r['nrr']:.3f}")
    await update.message.reply_text("\n".join(lines))


async def choose_points_tournament(update):
    rows = [r for r in tournament_rows() if r["category"] in ("TEAM", "MIXED")]
    if not rows:
        await update.message.reply_text("No team or mixed tournaments available.")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"#{r['id']} {r['name']}", callback_data=f"points:{r['id']}")]
        for r in rows
    ])
    await update.message.reply_text("Choose a tournament:", reply_markup=kb)


async def player_stats(update, telegram_id):
    with db() as con:
        p = con.execute("SELECT * FROM players WHERE telegram_id=?", (telegram_id,)).fetchone()
        if not p:
            await update.message.reply_text("Send /start first.")
            return
        s = con.execute("""
            SELECT COUNT(DISTINCT match_id) AS matches,
                   COUNT(DISTINCT CASE WHEN runs IS NOT NULL THEN match_id END) AS innings,
                   COALESCE(SUM(runs),0) AS runs, COALESCE(SUM(balls),0) AS balls,
                   COALESCE(SUM(fours),0) AS fours, COALESCE(SUM(sixes),0) AS sixes,
                   COALESCE(SUM(wickets),0) AS wickets,
                   COALESCE(SUM(runs_conceded),0) AS conceded,
                   COALESCE(SUM(balls_bowled),0) AS bowled,
                   COALESCE(SUM(catches),0) AS catches,
                   MAX(runs) AS best
            FROM player_match_stats WHERE player_id=?
        """, (p["id"],)).fetchone()
        outs = con.execute("""
            SELECT COUNT(*) FROM player_match_stats
            WHERE player_id=? AND runs IS NOT NULL
        """, (p["id"],)).fetchone()[0]
    sr = 100 * s["runs"] / s["balls"] if s["balls"] else 0
    avg = s["runs"] / outs if outs else 0
    econ = 6 * s["conceded"] / s["bowled"] if s["bowled"] else 0
    await update.message.reply_text(
        f"📈 PLAYER CARD: {p['name']}\n"
        f"Matches with recorded stats: {s['matches']}\n"
        f"Innings recorded: {outs}\nRuns: {s['runs']}\nHighest score: {s['best'] or 0}\n"
        f"Runs/innings: {avg:.2f}\nStrike rate: {sr:.2f}\n"
        f"Fours: {s['fours']} | Sixes: {s['sixes']}\n"
        f"Wickets: {s['wickets']}\nBowling economy: {econ:.2f}\n"
        f"Catches: {s['catches']}"
    )


async def leaderboard(update):
    with db() as con:
        rows = con.execute("""
            SELECT p.name, SUM(s.runs) AS runs, SUM(s.wickets) AS wickets
            FROM players p JOIN player_match_stats s ON s.player_id=p.id
            GROUP BY p.id ORDER BY runs DESC LIMIT 20
        """).fetchall()
    await update.message.reply_text(
        "🏅 RUNS LEADERBOARD\n" +
        ("\n".join(f"{i+1}. {r['name']} — {r['runs']} runs | {r['wickets']} wickets" for i, r in enumerate(rows))
         if rows else "No player statistics recorded yet.")
    )


async def mvp_ranking(update):
    with db() as con:
        rows = con.execute("""
            SELECT p.name,
              COALESCE(SUM(s.runs),0) + 20*COALESCE(SUM(s.wickets),0) +
              10*COALESCE(SUM(s.catches),0) AS points
            FROM players p JOIN player_match_stats s ON s.player_id=p.id
            GROUP BY p.id ORDER BY points DESC LIMIT 20
        """).fetchall()
    await update.message.reply_text(
        "⭐ MVP RANKING\nFormula: runs + 20 per wicket + 10 per catch\n" +
        ("\n".join(f"{i+1}. {r['name']} — {r['points']} points" for i, r in enumerate(rows))
         if rows else "No player statistics recorded yet.")
    )


async def team_stats(update):
    with db() as con:
        rows = con.execute("""
            SELECT t.id,t.name,COUNT(m.id) AS played,
              SUM(CASE WHEN m.winner_id=t.id THEN 1 ELSE 0 END) AS wins
            FROM teams t LEFT JOIN matches m ON m.match_type='TEAM'
              AND (m.side1_id=t.id OR m.side2_id=t.id) AND m.status='Completed'
            WHERE t.approved=1 GROUP BY t.id ORDER BY wins DESC,t.name
        """).fetchall()
    await update.message.reply_text(
        "📋 TEAM STATISTICS\n" +
        ("\n".join(f"{r['name']}: {r['wins'] or 0} wins / {r['played']} matches" for r in rows)
         if rows else "No approved teams.")
    )


# ---------------- APPROVALS & CHALLENGES ----------------
async def show_approvals(update):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only.")
        return
    with db() as con:
        solo = con.execute("""
            SELECT e.id,t.name AS tournament,p.name AS player
            FROM solo_entries e JOIN tournaments t ON t.id=e.tournament_id
            JOIN players p ON p.id=e.player_id WHERE e.approved=0
        """).fetchall()
        teams = con.execute("""
            SELECT tm.id,tm.name,t.name AS tournament
            FROM teams tm JOIN tournaments t ON t.id=tm.tournament_id WHERE tm.approved=0
        """).fetchall()
    for r in solo:
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve", callback_data=f"soloapprove:{r['id']}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"soloreject:{r['id']}")
        ]])
        await update.message.reply_text(
            f"Solo entry #{r['id']}: {r['player']} — {r['tournament']}", reply_markup=kb
        )
    for r in teams:
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve", callback_data=f"teamapprove:{r['id']}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"teamreject:{r['id']}")
        ]])
        await update.message.reply_text(
            f"Team #{r['id']}: {r['name']} — {r['tournament']}", reply_markup=kb
        )
    if not solo and not teams:
        await update.message.reply_text("No pending approvals.")


async def create_challenge(update, tournament_id, opponent_telegram_id):
    challenger_uid = update.effective_user.id
    if challenger_uid == opponent_telegram_id:
        await update.message.reply_text("You cannot challenge yourself.")
        return
    with db() as con:
        challenger = con.execute("SELECT * FROM players WHERE telegram_id=?", (challenger_uid,)).fetchone()
        opponent = con.execute("SELECT * FROM players WHERE telegram_id=?", (opponent_telegram_id,)).fetchone()
        tour = con.execute("SELECT * FROM tournaments WHERE id=?", (tournament_id,)).fetchone()
        if not challenger or not opponent:
            await update.message.reply_text("Both players must open this bot and send /start first.")
            return
        if not tour or tour["status"] != "Open" or tour["category"] not in ("SOLO", "MIXED"):
            await update.message.reply_text("Choose a SOLO or MIXED tournament ID.")
            return
        cur = con.execute("""
            INSERT INTO challenges(tournament_id,challenger_player_id,opponent_player_id,created_at)
            VALUES(?,?,?,?)
        """, (tournament_id, challenger["id"], opponent["id"], datetime.now(timezone.utc).isoformat()))
        challenge_id = cur.lastrowid
        opponent_name = opponent["name"]
    # Telegram only allows messaging users who have started the bot.
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Accept", callback_data=f"challenge_accept:{challenge_id}"),
        InlineKeyboardButton("❌ Decline", callback_data=f"challenge_decline:{challenge_id}")
    ]])
    try:
        await context_bot(update).send_message(
            chat_id=opponent_telegram_id,
            text=f"⚔️ Head-to-head challenge from {update.effective_user.full_name} "
                 f"for tournament {tour['name']} (#{tournament_id}).",
            reply_markup=kb
        )
        await update.message.reply_text(f"Challenge sent to {opponent_name}. Waiting for acceptance.")
    except Exception:
        await update.message.reply_text(
            "Challenge saved, but Telegram could not deliver the invitation. "
            "Ask the opponent to open the bot and press /start, then try again."
        )


def context_bot(update):
    return update.get_bot()



# ---------------- ADVANCED ADMIN DASHBOARD ----------------
async def admin_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    with db() as con:
        counts = {}
        for table in ("players", "tournaments", "teams", "matches", "challenges"):
            counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        pending_solo = con.execute("SELECT COUNT(*) FROM solo_entries WHERE approved=0").fetchone()[0]
        pending_teams = con.execute("SELECT COUNT(*) FROM teams WHERE approved=0").fetchone()[0]
        live = con.execute("SELECT COUNT(*) FROM matches WHERE status='Live'").fetchone()[0]
        completed = con.execute("SELECT COUNT(*) FROM matches WHERE status='Completed'").fetchone()[0]
        pending_challenges = con.execute("SELECT COUNT(*) FROM challenges WHERE status='Pending'").fetchone()[0]
        recent = con.execute(
            "SELECT id,name,category,format,status FROM tournaments ORDER BY id DESC LIMIT 5"
        ).fetchall()

    recent_text = "\n".join(
        f"#{r['id']} {r['name']} · {r['category']} · {r['format']} · {r['status']}"
        for r in recent
    ) or "No tournaments yet."
    text = (
        "📊 ADMIN DASHBOARD\n\n"
        f"👥 Registered players: {counts['players']}\n"
        f"🏆 Tournaments: {counts['tournaments']}\n"
        f"🛡 Teams: {counts['teams']}\n"
        f"🏏 Matches: {counts['matches']} (🔴 Live {live} · ✅ Completed {completed})\n"
        f"⚔️ Challenges: {counts['challenges']} (⏳ Pending {pending_challenges})\n"
        f"📝 Pending approvals: {pending_solo + pending_teams} "
        f"(Solo {pending_solo} · Teams {pending_teams})\n\n"
        f"RECENT TOURNAMENTS\n{recent_text}"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data="admindash:refresh"),
         InlineKeyboardButton("📋 Tournaments", callback_data="admindash:tournaments")],
        [InlineKeyboardButton("📣 Broadcast help", callback_data="admindash:broadcast")]
    ])
    await update.effective_message.reply_text(text, reply_markup=keyboard)


async def send_bot_health(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    me = await context.bot.get_me()
    with db() as con:
        db_ok = con.execute("PRAGMA quick_check").fetchone()[0]
        players = con.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    await update.effective_message.reply_text(
        "🤖 BOT HEALTH\n\n"
        f"Status: Running (request answered)\n"
        f"Bot: @{me.username}\n"
        f"Database: {db_ok}\n"
        f"Registered players: {players}\n"
        f"Database file: {DB_PATH}\n\n"
        "Note: this checks the bot process when you request it; it is not an external uptime monitor."
    )


async def send_database_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    # Use SQLite's backup API so the backup is consistent even while the bot is active.
    with tempfile.TemporaryDirectory() as tmpdir:
        backup_path = Path(tmpdir) / f"arena_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sqlite3"
        source = sqlite3.connect(DB_PATH)
        target = sqlite3.connect(str(backup_path))
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        with backup_path.open("rb") as f:
            await update.effective_message.reply_document(
                document=f,
                filename=backup_path.name,
                caption="💾 SQLite database backup. Store this file privately."
            )


async def show_user_management(update: Update):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    with db() as con:
        rows = con.execute(
            "SELECT id,telegram_id,name,created_at FROM players ORDER BY id DESC LIMIT 20"
        ).fetchall()
        total = con.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    body = "\n".join(
        f"DB #{r['id']} · {r['name']} · TG ID {r['telegram_id']}"
        for r in rows
    ) or "No registered users."
    await update.effective_message.reply_text(
        f"👤 USER MANAGEMENT · {total} registered\n"
        "Showing latest 20 users. Telegram IDs are private admin data.\n\n" + body
    )


async def show_tournament_controls(update: Update):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    rows = tournament_rows()
    if not rows:
        await update.effective_message.reply_text("No tournaments to manage.")
        return
    for r in rows[:20]:
        status = r["status"]
        next_status = "Closed" if status == "Open" else "Open"
        label = "🔒 Close" if status == "Open" else "🔓 Re-open"
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(f"{label} tournament", callback_data=f"tourstatus:{r['id']}:{next_status}")
        ]])
        await update.effective_message.reply_text(
            f"#{r['id']} {r['name']} · {r['category']} · {r['format']} · Status: {status}",
            reply_markup=kb
        )


async def start_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    context.user_data["flow"] = "broadcast_preview"
    await update.effective_message.reply_text(
        "Send the announcement text. I will show a preview and ask for confirmation before sending.\n"
        "Use /cancel to stop."
    )


async def confirm_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE, message_text: str):
    with db() as con:
        ids = [r["telegram_id"] for r in con.execute("SELECT telegram_id FROM players").fetchall()]
    sent = 0
    failed = 0
    await update.effective_message.reply_text(f"📣 Sending announcement to {len(ids)} registered users…")
    for uid in ids:
        try:
            await context.bot.send_message(chat_id=uid, text=message_text)
            sent += 1
        except Exception as exc:
            logging.warning("Broadcast to %s failed: %s", uid, exc)
            failed += 1
    await update.effective_message.reply_text(
        f"📣 Broadcast finished.\nDelivered: {sent}\nFailed: {failed}",
        reply_markup=admin_menu()
    )


# ---------------- MESSAGE INPUT FLOWS ----------------
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text.strip()
    with db() as con:
        pid = get_player(con, user.id, user.full_name)
    flow = context.user_data.get("flow")

    if text == "🔙 Main Menu":
        context.user_data.pop("flow", None)
        await update.message.reply_text("Main menu", reply_markup=main_menu(user.id))
        return
    if text == "🛠 Admin Panel":
        await admin_command(update, context)
        return

    if flow:
        try:
            if flow == "broadcast_preview":
                if not text:
                    await update.message.reply_text("Announcement cannot be empty.")
                    return
                context.user_data["broadcast_text"] = text
                context.user_data["flow"] = "broadcast_confirm"
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ Send to all users", callback_data="broadcast:confirm"),
                    InlineKeyboardButton("❌ Cancel", callback_data="broadcast:cancel")
                ]])
                await update.message.reply_text(
                    f"📣 BROADCAST PREVIEW\n\n{text}\n\nConfirm sending this to all registered users?",
                    reply_markup=kb
                )
                return

            if flow == "broadcast_confirm":
                await update.message.reply_text(
                    "Broadcast is awaiting confirmation. Use the buttons above or /cancel."
                )
                return

            if flow == "create_tournament":
                parts = [x.strip() for x in text.split("|")]
                if len(parts) != 4:
                    await update.message.reply_text(
                        "Format: Name | SOLO/TEAM/MIXED | T5/T10/T20/T30 | Squad size\n"
                        "Example: Summer Cup | MIXED | T20 | 8"
                    )
                    return
                name, category, fmt, size = parts
                category, fmt = category.upper(), fmt.upper()
                if category not in ("SOLO", "TEAM", "MIXED") or fmt not in ("T5", "T10", "T20", "T30"):
                    await update.message.reply_text("Invalid category or format.")
                    return
                size = int(size)
                if size < 1 or size > 30:
                    await update.message.reply_text("Squad size must be between 1 and 30.")
                    return
                if category == "SOLO":
                    size = 1
                with db() as con:
                    cur = con.execute(
                        "INSERT INTO tournaments(name,category,format,team_size,created_at) VALUES(?,?,?,?,?)",
                        (name, category, fmt, size, datetime.now(timezone.utc).isoformat())
                    )
                context.user_data.pop("flow", None)
                await update.message.reply_text(f"✅ Tournament created! ID: {cur.lastrowid}", reply_markup=admin_menu())
                return

            if flow == "join_solo":
                tid = int(text)
                with db() as con:
                    t = con.execute("SELECT * FROM tournaments WHERE id=?", (tid,)).fetchone()
                    if not t or t["status"] != "Open" or t["category"] not in ("SOLO", "MIXED"):
                        await update.message.reply_text("Tournament not found or solo entries are not allowed.")
                        return
                    con.execute("INSERT INTO solo_entries(tournament_id,player_id) VALUES(?,?)", (tid, pid))
                context.user_data.pop("flow", None)
                await update.message.reply_text("✅ Solo registration submitted for admin approval.")
                return

            if flow == "register_team":
                parts = [x.strip() for x in text.split("|")]
                if len(parts) != 3:
                    await update.message.reply_text(
                        "Format: Tournament ID | Team name | Player Telegram IDs (comma-separated)\n"
                        "Example: 1 | Smashers | 111111,222222,333333"
                    )
                    return
                tid, team_name = int(parts[0]), parts[1]
                member_ids = [int(x.strip()) for x in parts[2].split(",") if x.strip()]
                if len(set(member_ids)) != len(member_ids):
                    await update.message.reply_text("Duplicate player IDs found.")
                    return
                if user.id not in member_ids:
                    member_ids.insert(0, user.id)
                with db() as con:
                    t = con.execute("SELECT * FROM tournaments WHERE id=?", (tid,)).fetchone()
                    if not t or t["status"] != "Open" or t["category"] not in ("TEAM", "MIXED"):
                        await update.message.reply_text("Tournament not found or team entries are not allowed.")
                        return
                    if len(member_ids) != t["team_size"]:
                        await update.message.reply_text(
                            f"This tournament requires exactly {t['team_size']} players per team. "
                            f"You submitted {len(member_ids)}."
                        )
                        return
                    placeholders = ",".join("?" for _ in member_ids)
                    members = con.execute(
                        f"SELECT id,telegram_id FROM players WHERE telegram_id IN ({placeholders})",
                        member_ids
                    ).fetchall()
                    if len(members) != len(member_ids):
                        await update.message.reply_text("Every player must open the bot and send /start first.")
                        return
                    cur = con.execute(
                        "INSERT INTO teams(tournament_id,name,captain_player_id) VALUES(?,?,?)",
                        (tid, team_name, pid)
                    )
                    team_id = cur.lastrowid
                    for m in members:
                        con.execute("INSERT INTO team_players(team_id,player_id) VALUES(?,?)", (team_id, m["id"]))
                context.user_data.pop("flow", None)
                await update.message.reply_text("✅ Team submitted for admin approval.")
                return

            if flow == "h2h_tournament":
                context.user_data["h2h_tournament"] = int(text)
                context.user_data["flow"] = "h2h_opponent"
                await update.message.reply_text("Now send opponent's Telegram user ID:")
                return

            if flow == "h2h_opponent":
                tid = context.user_data.pop("h2h_tournament")
                opponent_uid = int(text)
                context.user_data.pop("flow", None)
                await create_challenge(update, tid, opponent_uid)
                return

            if flow == "create_match":
                parts = [x.strip() for x in text.split("|")]
                if len(parts) != 5:
                    await update.message.reply_text(
                        "Format: Tournament ID | SOLO/TEAM | Side 1 database ID | Side 2 database ID | Date/time"
                    )
                    return
                tid, match_type, s1, s2, when = int(parts[0]), parts[1].upper(), int(parts[2]), int(parts[3]), parts[4]
                if match_type not in ("SOLO", "TEAM") or s1 == s2:
                    await update.message.reply_text("Invalid match type or same competitor.")
                    return
                with db() as con:
                    t = con.execute("SELECT * FROM tournaments WHERE id=?", (tid,)).fetchone()
                    if not t:
                        await update.message.reply_text("Tournament ID not found.")
                        return
                    if match_type == "TEAM":
                        valid = con.execute(
                            "SELECT COUNT(*) n FROM teams WHERE id IN (?,?) AND tournament_id=? AND approved=1",
                            (s1, s2, tid)
                        ).fetchone()["n"] == 2
                    else:
                        valid = con.execute(
                            "SELECT COUNT(*) n FROM solo_entries WHERE player_id IN (?,?) AND tournament_id=? AND approved=1",
                            (s1, s2, tid)
                        ).fetchone()["n"] == 2
                    if not valid:
                        await update.message.reply_text("Both competitors must be approved entries in this tournament.")
                        return
                    cur = con.execute(
                        "INSERT INTO matches(tournament_id,match_type,side1_id,side2_id,scheduled_at) VALUES(?,?,?,?,?)",
                        (tid, match_type, s1, s2, when)
                    )
                context.user_data.pop("flow", None)
                await update.message.reply_text(f"✅ Match #{cur.lastrowid} scheduled.", reply_markup=admin_menu())
                return

            if flow == "update_innings":
                parts = [x.strip() for x in text.split("|")]
                if len(parts) != 5:
                    await update.message.reply_text(
                        "Format: Match ID | Innings 1/2 | Runs | Wickets | Overs\nExample: 5 | 1 | 142 | 6 | 19.4"
                    )
                    return
                mid, innings, runs, wickets = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                balls = parse_overs(parts[4])
                if innings not in (1, 2) or min(runs, wickets, balls) < 0 or wickets > 10:
                    await update.message.reply_text("Invalid innings values.")
                    return
                with db() as con:
                    m = con.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
                    if not m:
                        await update.message.reply_text("Match ID not found.")
                        return
                    t = con.execute("SELECT format FROM tournaments WHERE id=?", (m["tournament_id"],)).fetchone()
                    max_overs = int(t["format"][1:])
                    if balls > max_overs * 6:
                        await update.message.reply_text(f"{t['format']} allows at most {max_overs} overs.")
                        return
                    if innings == 1:
                        con.execute(
                            "UPDATE matches SET runs1=?,wickets1=?,balls1=?,status='Live' WHERE id=?",
                            (runs, wickets, balls, mid)
                        )
                        msg = "First innings saved. Match remains live."
                    else:
                        con.execute(
                            "UPDATE matches SET runs2=?,wickets2=?,balls2=?,status='Completed' WHERE id=?",
                            (runs, wickets, balls, mid)
                        )
                        updated = con.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
                        if runs > updated["runs1"]:
                            winner = updated["side2_id"]
                            result = "Side 2 won"
                        elif runs < updated["runs1"]:
                            winner = updated["side1_id"]
                            result = "Side 1 won"
                        else:
                            winner = None
                            result = "Match tied"
                        con.execute(
                            "UPDATE matches SET winner_id=?,result_text=? WHERE id=?",
                            (winner, result, mid)
                        )
                        msg = f"Second innings saved. {result}."
                context.user_data.pop("flow", None)
                await update.message.reply_text("✅ " + msg, reply_markup=admin_menu())
                return

            if flow == "add_player_stats":
                parts = [x.strip() for x in text.split("|")]
                if len(parts) != 11:
                    await update.message.reply_text(
                        "Format: Match ID | Telegram ID | Innings | Runs | Balls | 4s | 6s | "
                        "Wickets | Runs conceded | Balls bowled (balls) | Catches"
                    )
                    return
                mid, tuid, inn, runs, balls, fours, sixes, wkts, conceded, bowled, catches = map(int, parts)
                if min(inn, runs, balls, fours, sixes, wkts, conceded, bowled, catches) < 0 or inn not in (1, 2):
                    await update.message.reply_text("Invalid statistics.")
                    return
                if fours * 4 + sixes * 6 > runs or balls < 0:
                    await update.message.reply_text("Boundary runs cannot exceed total runs.")
                    return
                with db() as con:
                    pr = con.execute("SELECT id FROM players WHERE telegram_id=?", (tuid,)).fetchone()
                    match = con.execute("SELECT id FROM matches WHERE id=?", (mid,)).fetchone()
                    if not pr or not match:
                        await update.message.reply_text("Player or match not found. Player must send /start.")
                        return
                    con.execute("""
                        INSERT INTO player_match_stats(
                          match_id,player_id,innings,runs,balls,fours,sixes,wickets,
                          runs_conceded,balls_bowled,catches
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(match_id,player_id,innings) DO UPDATE SET
                          runs=excluded.runs,balls=excluded.balls,fours=excluded.fours,
                          sixes=excluded.sixes,wickets=excluded.wickets,
                          runs_conceded=excluded.runs_conceded,
                          balls_bowled=excluded.balls_bowled,catches=excluded.catches
                    """, (mid, pr["id"], inn, runs, balls, fours, sixes, wkts, conceded, bowled, catches))
                context.user_data.pop("flow", None)
                await update.message.reply_text("✅ Player statistics saved.", reply_markup=admin_menu())
                return

        except sqlite3.IntegrityError:
            await update.message.reply_text("Duplicate registration or invalid linked ID. Check and retry.")
            return
        except ValueError as e:
            await update.message.reply_text(f"Invalid input: {e}")
            return
        except Exception:
            logging.exception("Input flow error")
            await update.message.reply_text("Could not process this input. Check the format and try again.")
            return

    # User menu
    if text == "🏆 Tournaments":
        await update.message.reply_text(tournament_summary())
    elif text == "📝 Join Solo":
        context.user_data["flow"] = "join_solo"
        await update.message.reply_text("Send tournament ID. Only SOLO or MIXED tournaments accept solo entries.")
    elif text == "👥 Register Team":
        context.user_data["flow"] = "register_team"
        await update.message.reply_text(
            "Send: Tournament ID | Team name | Player Telegram IDs (comma-separated)\n"
            "Example: 1 | Smashers | 111111,222222,333333\n"
            "Include your own ID; every player must send /start first."
        )
    elif text == "⚔️ Head-to-Head":
        context.user_data["flow"] = "h2h_tournament"
        await update.message.reply_text("Send the SOLO or MIXED tournament ID for your challenge.")
    elif text == "📅 Fixtures":
        await send_fixtures(update)
    elif text == "🔴 Live Scorecard":
        await send_fixtures(update, True)
    elif text == "📊 Points Table":
        await choose_points_tournament(update)
    elif text == "📈 My Stats":
        await player_stats(update, user.id)
    elif text == "🏅 Leaderboard":
        await leaderboard(update)
    elif text == "⭐ MVP Ranking":
        await mvp_ranking(update)
    elif text == "📋 Team Stats":
        await team_stats(update)
    elif text == "ℹ️ Help":
        await update.message.reply_text(
            "Use menu buttons. /myid shows your Telegram ID. /cancel stops an active input.\n"
            "Manual scoring is entered by an admin. Player stats are added separately by an admin."
        )
    # Admin menu
    elif text == "📊 Dashboard" and is_admin(user.id):
        await admin_dashboard(update, context)
    elif text == "🤖 Bot Health" and is_admin(user.id):
        await send_bot_health(update, context)
    elif text == "💾 Database Backup" and is_admin(user.id):
        await send_database_backup(update, context)
    elif text == "👤 User Management" and is_admin(user.id):
        await show_user_management(update)
    elif text == "🎛 Tournament Control" and is_admin(user.id):
        await show_tournament_controls(update)
    elif text == "📣 Broadcast" and is_admin(user.id):
        await start_broadcast(update, context)
    elif text == "➕ Create Tournament" and is_admin(user.id):
        context.user_data["flow"] = "create_tournament"
        await update.message.reply_text(
            "Send: Name | SOLO/TEAM/MIXED | T5/T10/T20/T30 | Squad size\n"
            "Example: Summer Cup | MIXED | T20 | 8\n"
            "For SOLO, squad size is automatically 1."
        )
    elif text == "✅ Approvals":
        await show_approvals(update)
    elif text == "📆 Create Match" and is_admin(user.id):
        context.user_data["flow"] = "create_match"
        await update.message.reply_text(
            "Send: Tournament ID | SOLO/TEAM | Side 1 database ID | Side 2 database ID | Date/time"
        )
    elif text == "✍️ Update Innings" and is_admin(user.id):
        context.user_data["flow"] = "update_innings"
        await update.message.reply_text(
            "Send: Match ID | Innings 1/2 | Runs | Wickets | Overs\n"
            "Example: 5 | 1 | 142 | 6 | 19.4\n"
            "Use cricket overs notation: 19.4 means 19 overs and 4 balls."
        )
    elif text == "🧾 Add Player Stats" and is_admin(user.id):
        context.user_data["flow"] = "add_player_stats"
        await update.message.reply_text(
            "Send: Match ID | Telegram ID | Innings | Runs | Balls | 4s | 6s | "
            "Wickets | Runs conceded | Balls bowled (balls) | Catches"
        )
    elif text == "📋 All Matches" and is_admin(user.id):
        await send_fixtures(update)
    else:
        await update.message.reply_text("Please choose a menu button or send /start.")


# ---------------- INLINE BUTTONS ----------------
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data

    if data.startswith("admindash:"):
        if not is_admin(q.from_user.id):
            await q.message.reply_text("⛔ Admin only.")
            return
        action = data.split(":", 1)[1]
        if action == "refresh":
            await q.edit_message_reply_markup(reply_markup=None)
            await admin_dashboard(update, context)
        elif action == "tournaments":
            await q.edit_message_reply_markup(reply_markup=None)
            await show_tournament_controls(update)
        elif action == "broadcast":
            await q.message.reply_text("Use the 📣 Broadcast button in the Admin Panel.")
        return

    if data.startswith("tourstatus:"):
        if not is_admin(q.from_user.id):
            await q.message.reply_text("⛔ Admin only.")
            return
        _, tid_text, status = data.split(":")
        tid = int(tid_text)
        with db() as con:
            cur = con.execute(
                "UPDATE tournaments SET status=? WHERE id=?",
                (status, tid)
            )
        await q.edit_message_text(
            f"✅ Tournament #{tid} status updated to {status}."
            if cur.rowcount else "Tournament not found."
        )
        return

    if data.startswith("broadcast:"):
        if not is_admin(q.from_user.id):
            await q.message.reply_text("⛔ Admin only.")
            return
        action = data.split(":", 1)[1]
        if action == "cancel":
            context.user_data.pop("flow", None)
            context.user_data.pop("broadcast_text", None)
            await q.edit_message_text("Broadcast cancelled.")
            return
        if action == "confirm":
            message_text = context.user_data.get("broadcast_text")
            if not message_text:
                await q.edit_message_text("Broadcast draft expired. Start again.")
                return
            context.user_data.pop("flow", None)
            context.user_data.pop("broadcast_text", None)
            await q.edit_message_text("Broadcast confirmed.")
            # Run the broadcast in this callback request; failures are counted per recipient.
            with db() as con:
                ids = [r["telegram_id"] for r in con.execute("SELECT telegram_id FROM players").fetchall()]
            sent = failed = 0
            status_msg = await q.message.reply_text(f"📣 Sending to {len(ids)} registered users…")
            for uid in ids:
                try:
                    await context.bot.send_message(chat_id=uid, text=message_text)
                    sent += 1
                except Exception as exc:
                    logging.warning("Broadcast to %s failed: %s", uid, exc)
                    failed += 1
            await status_msg.edit_text(f"📣 Broadcast complete. Delivered: {sent} · Failed: {failed}")
        return

    if data.startswith("points:"):
        await send_points(q.message, int(data.split(":")[1]))
        return

    if data.startswith("challenge_accept:") or data.startswith("challenge_decline:"):
        action, cid_text = data.split(":")
        cid = int(cid_text)
        with db() as con:
            ch = con.execute("""
                SELECT c.*, opp.telegram_id AS opponent_uid
                FROM challenges c
                JOIN players opp ON opp.id=c.opponent_player_id
                WHERE c.id=?
            """, (cid,)).fetchone()
            if not ch:
                await q.edit_message_text("Challenge no longer exists.")
                return
            if q.from_user.id != ch["opponent_uid"]:
                await q.message.reply_text("Only the challenged player can respond.")
                return
            if ch["status"] != "Pending":
                await q.edit_message_text(f"Challenge is already {ch['status'].lower()}.")
                return
            if action == "challenge_decline":
                con.execute("UPDATE challenges SET status='Declined' WHERE id=?", (cid,))
                await q.edit_message_text("Challenge declined.")
                return
            cur = con.execute("""
                INSERT INTO matches(tournament_id,match_type,side1_id,side2_id,scheduled_at,status)
                VALUES(?,'SOLO',?,?,?,'Scheduled')
            """, (ch["tournament_id"], ch["challenger_player_id"], ch["opponent_player_id"], "To be arranged"))
            con.execute("UPDATE challenges SET status='Accepted',match_id=? WHERE id=?", (cur.lastrowid, cid))
        await q.edit_message_text(f"✅ Challenge accepted! Match #{cur.lastrowid} has been created.")
        return

    if not is_admin(q.from_user.id):
        await q.message.reply_text("⛔ Admin only.")
        return

    action, id_text = data.split(":")
    item_id = int(id_text)
    with db() as con:
        if action == "soloapprove":
            con.execute("UPDATE solo_entries SET approved=1 WHERE id=?", (item_id,))
            msg = "Solo entry approved."
        elif action == "soloreject":
            con.execute("DELETE FROM solo_entries WHERE id=? AND approved=0", (item_id,))
            msg = "Solo entry rejected."
        elif action == "teamapprove":
            con.execute("UPDATE teams SET approved=1 WHERE id=?", (item_id,))
            msg = "Team approved."
        elif action == "teamreject":
            con.execute("DELETE FROM teams WHERE id=? AND approved=0", (item_id,))
            msg = "Team rejected."
        else:
            msg = "Unknown action."
    await q.edit_message_reply_markup(reply_markup=None)
    await q.message.reply_text(msg)


async def post_init(app: Application):
    await app.bot.set_my_commands([
        BotCommand("start", "Open main menu"),
        BotCommand("admin", "Open admin panel"),
        BotCommand("dashboard", "Show admin dashboard"),
        BotCommand("myid", "Show your Telegram ID"),
        BotCommand("cancel", "Cancel current action"),
        BotCommand("gifsettings", "Show global GIF settings (admins)"),
        BotCommand("setgif", "Set a global event GIF (admins)"),
        BotCommand("viewgifs", "Preview configured GIFs (admins)"),
        BotCommand("resetgifs", "Reset global GIF settings (admins)"),
        BotCommand("bowlerpolicy", "Show bowler timer and penalty policy")
    ])


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logging.exception("Unhandled bot error", exc_info=context.error)


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Add it to hosting environment secrets.")
    if not ADMIN_IDS:
        logging.warning("ADMIN_IDS is empty. Admin menu will not appear.")
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("dashboard", admin_dashboard))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("gifsettings", gifsettings_command))
    app.add_handler(CommandHandler("setgif", setgif_command))
    app.add_handler(CommandHandler("viewgifs", viewgifs_command))
    app.add_handler(CommandHandler("resetgifs", resetgifs_command))
    app.add_handler(CommandHandler("bowlerpolicy", bowlerpolicy_command))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.ANIMATION, handle_gif_upload))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(error_handler)
    logging.info("Cricket Tournament Arena V4.1 tournament + timer policy build started (based on V3.1).")
    app.run_polling()


if __name__ == "__main__":
    main()
