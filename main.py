 
import os
import re
import time
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import vk_api
from vk_api.bot_longpoll import VkBotLongPoll, VkBotEventType

TOKEN = os.getenv("VK_TOKEN")
PORT = int(os.getenv("PORT", "3000"))
GROUP_ID = 244615931
DIRECTOR_ID = 778171723
DB_PATH = "chapman.db"

if not TOKEN:
    raise RuntimeError("Не задан VK_TOKEN")

DEFAULT_ROLES = [
    ("Заместитель генерального директора", 90),
    ("Заместитель руководителя", 80),
    ("Куратор администрации", 70),
    ("Куратор агентов поддержки", 60),
    ("Модератор", 50),
    ("Агент поддержки", 40),
]


def connect_db():
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.execute("PRAGMA journal_mode=WAL")
    return db


def init_db():
    with connect_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS roles (
            peer_id INTEGER NOT NULL,
            name TEXT NOT NULL COLLATE NOCASE,
            rank INTEGER NOT NULL,
            is_default INTEGER DEFAULT 0,
            PRIMARY KEY(peer_id, name)
        );

        CREATE TABLE IF NOT EXISTS assignments (
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role_name TEXT NOT NULL COLLATE NOCASE,
            UNIQUE(peer_id, user_id, role_name)
        );

        CREATE TABLE IF NOT EXISTS economy (
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            balance INTEGER DEFAULT 0,
            last_work INTEGER DEFAULT 0,
            PRIMARY KEY(peer_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            moderator_id INTEGER NOT NULL,
            reason TEXT,
            created INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS moderation (
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            expires INTEGER DEFAULT 0,
            reason TEXT,
            PRIMARY KEY(peer_id, user_id, kind)
        );
        """)


def ensure_roles(peer_id):
    with connect_db() as db:
        for name, rank in DEFAULT_ROLES:
            db.execute("""
                INSERT OR IGNORE INTO roles
                VALUES (?, ?, ?, 1)
            """, (peer_id, name, rank))


def get_roles(peer_id):
    with connect_db() as db:
        return db.execute("""
            SELECT name, rank FROM roles
            WHERE peer_id = ? ORDER BY rank DESC
        """, (peer_id,)).fetchall()


def get_user_roles(peer_id, user_id):
    if user_id == DIRECTOR_ID:
        return [("Генеральный директор", 100)]

    with connect_db() as db:
        return db.execute("""
            SELECT r.name, r.rank
            FROM assignments a
            JOIN roles r
              ON r.peer_id = a.peer_id
             AND r.name = a.role_name
            WHERE a.peer_id = ? AND a.user_id = ?
            ORDER BY r.rank DESC
        """, (peer_id, user_id)).fetchall()


def get_rank(peer_id, user_id):
    return max(
        (rank for _, rank in get_user_roles(peer_id, user_id)),
        default=0
    )


def assign_role(peer_id, user_id, role_name):
    with connect_db() as db:
        role = db.execute("""
            SELECT name FROM roles
            WHERE peer_id = ? AND name = ?
        """, (peer_id, role_name)).fetchone()

        if not role:
            return False

        db.execute("""
            INSERT OR IGNORE INTO assignments
            VALUES (?, ?, ?)
        """, (peer_id, user_id, role[0]))
    return True


def remove_roles(peer_id, user_id):
    if user_id == DIRECTOR_ID:
        return False

    with connect_db() as db:
        db.execute("""
            DELETE FROM assignments
            WHERE peer_id = ? AND user_id = ?
        """, (peer_id, user_id))
    return True


def get_target(message, command):
    # Можно ответить на сообщение пользователя командой
    reply = message.get("reply_message")
    if reply and int(reply.get("from_id", 0)) > 0:
        return int(reply["from_id"])

    # Или указать ID: !бан 123456
    parts = command.split()
    if len(parts) > 1:
        match = re.search(r"\d+", parts[1])
        if match:
            return int(match.group())

    return None


def get_balance(peer_id, user_id):
    with connect_db() as db:
        db.execute("""
            INSERT OR IGNORE INTO economy(peer_id, user_id)
            VALUES (?, ?)
        """, (peer_id, user_id))
        row = db.execute("""
            SELECT balance FROM economy
            WHERE peer_id = ? AND user_id = ?
        """, (peer_id, user_id)).fetchone()
    return row[0]


def change_balance(peer_id, user_id, amount):
    with connect_db() as db:
        db.execute("""
            INSERT OR IGNORE INTO economy(peer_id, user_id)
            VALUES (?, ?)
        """, (peer_id, user_id))

        db.execute("""
            UPDATE economy SET balance = MAX(0, balance + ?)
            WHERE peer_id = ? AND user_id = ?
        """, (amount, peer_id, user_id))


def add_moderation(peer_id, user_id, kind, expires=0, reason=""):
    with connect_db() as db:
        db.execute("""
            INSERT OR REPLACE INTO moderation
            (peer_id, user_id, kind, expires, reason)
            VALUES (?, ?, ?, ?, ?)
        """, (peer_id, user_id, kind, expires, reason))


def is_blocked(peer_id, user_id, kind):
    with connect_db() as db:
        row = db.execute("""
            SELECT expires FROM moderation
            WHERE peer_id = ? AND user_id = ? AND kind = ?
        """, (peer_id, user_id, kind)).fetchone()

        if not row:
            return False

        if row[0] and row[0] < int(time.time()):
            db.execute("""
                DELETE FROM moderation
                WHERE peer_id = ? AND user_id = ? AND kind = ?
            """, (peer_id, user_id, kind))
            return False

        return True


def remove_moderation(peer_id, user_id, kind):
    with connect_db() as db:
        db.execute("""
            DELETE FROM moderation
            WHERE peer_id = ? AND user_id = ? AND kind = ?
        """, (peer_id, user_id, kind))


def remove_from_chat(api, peer_id, user_id):
    if peer_id < 2000000000:
        return False

    chat_id = peer_id - 2000000000
    api.messages.removeChatUser(
        chat_id=chat_id,
        user_id=user_id
    )
    return True


def handle_command(message, api):
    peer_id = int(message["peer_id"])
    user_id = int(message["from_id"])
    command = message.get("text", "").strip()
    lower = command.lower()

    if not command.startswith("!"):
        return None

    ensure_roles(peer_id)

    if is_blocked(peer_id, user_id, "ban"):
        return None

    if is_blocked(peer_id, user_id, "mute"):
        return None

    if lower == "!помощь":
        return (
            "🍷 CHAPMAN — ЧАТ-МЕНЕДЖЕР\n\n"
            "📌 Основные:\n"
            "!помощь\n!профиль\n!админы\n!роли\n\n"
            "💰 Экономика:\n"
            "!баланс\n!работа\n\n"
            "🛡 Модерация:\n"
            "!варн ID причина\n!варны ID\n"
            "!мут ID минуты\n!размут ID\n"
            "!бан ID\n!разбан ID\n!кик ID\n\n"
            "👑 Должности:\n"
            "!роль создать Название\n"
            "!роль выдать ID Название\n"
            "!роль снять ID\n"
            "!роль удалить Название\n\n"
            "Для выбора пользователя можно ответить "
            "на его сообщение командой."
        )

    if lower == "!профиль":
        roles = get_user_roles(peer_id, user_id)
        names = ", ".join(x[0] for x in roles) or "Участник"
        return (
            f"👤 Профиль\n"
            f"VK ID: {user_id}\n"
            f"Должность: {names}\n"
            f"Баланс: {get_balance(peer_id, user_id)} монет"
        )

    if lower == "!баланс":
        return f"💰 Баланс: {get_balance(peer_id, user_id)} монет"

    if lower == "!работа":
        now = int(time.time())

        with connect_db() as db:
            db.execute("""
                INSERT OR IGNORE INTO economy(peer_id, user_id)
                VALUES (?, ?)
            """, (peer_id, user_id))

            row = db.execute("""
                SELECT last_work FROM economy
                WHERE peer_id = ? AND user_id = ?
            """, (peer_id, user_id)).fetchone()

            if now - row[0] < 3600:
                minutes = (3600 - (now - row[0])) // 60 + 1
                return f"⏳ Попробуй снова через {minutes} мин."

            db.execute("""
                UPDATE economy
                SET balance = balance + 100, last_work = ?
                WHERE peer_id = ? AND user_id = ?
            """, (now, peer_id, user_id))

        return "💼 Ты заработал 100 монет!"

    if lower == "!роли":
        lines = ["🏷 Должности Chapman:"]
        lines.append("👑 Генеральный директор — 778171723")
        lines.extend(f"• {name} (ранг {rank})"
                     for name, rank in get_roles(peer_id))
        return "\n".join(lines)

    if lower == "!админы":
        lines = ["👑 Администрация Chapman:",
                 "Генеральный директор: 778171723"]

        with connect_db() as db:
            members = db.execute("""
                SELECT a.user_id, a.role_name
                FROM assignments a
                WHERE a.peer_id = ?
                ORDER BY a.role_name
            """, (peer_id,)).fetchall()

        lines.extend(f"{role}: {uid}" for uid, role in members)
        return "\n".join(lines)

    # Команды модерации требуют ранг модератора
    if lower.startswith(("!варн", "!мут", "!размут", "!бан",
                         "!разбан", "!кик")):

        if get_rank(peer_id, user_id) < 50:
            return "⛔ Недостаточно прав. Нужна должность модератора."

        target = get_target(message, command)

        if not target:
            return "Укажи ID или ответь на сообщение участника."

        if target == DIRECTOR_ID:
            return "⛔ Нельзя применять модерацию к генеральному директору."

        if target == user_id:
            return "⛔ Нельзя применить команду к самому себе."

        if get_rank(peer_id, target) >= get_rank(peer_id, user_id):
            return "⛔ Нельзя модерировать участника с равной или большей должностью."

        if lower.startswith("!варн"):
            reason = " ".join(command.split()[2:]) or "Причина не указана"

            with connect_db() as db:
                db.execute("""
                    INSERT INTO warnings
                    (peer_id, user_id, moderator_id, reason, created)
                    VALUES (?, ?, ?, ?, ?)
                """, (peer_id, target, user_id, reason, int(time.time())))

                count = db.execute("""
                    SELECT COUNT(*) FROM warnings
                    WHERE peer_id = ? AND user_id = ?
                """, (peer_id, target)).fetchone()[0]

            return f"⚠️ Выдано предупреждение ID {target}.\nПричина: {reason}\nВсего предупреждений: {count}"

        if lower.startswith("!варны"):
            with connect_db() as db:
                rows = db.execute("""
                    SELECT reason, moderator_id FROM warnings
                    WHERE peer_id = ? AND user_id = ?
                    ORDER BY id DESC LIMIT 10
                """, (peer_id, target)).fetchall()

            if not rows:
                return "У участника нет предупреждений."

            return "⚠️ Предупреждения:\n" + "\n".join(
                f"• {reason} (выдал {mod})" for reason, mod in rows
            )

        if lower.startswith("!мут"):
            parts = command.split()
            minutes = 30

            if len(parts) > 1 and parts[1].isdigit():
                minutes = int(parts[1])

            if minutes < 1 or minutes > 10080:
                return "Укажи время от 1 до 10080 минут."

            add_moderation(
                peer_id, target, "mute",
                int(time.time()) + minutes * 60
            )
            return f"🔇 Мут для ID {target} учтён на {minutes} мин. Он ограничивает команды бота, но не запрещает писать в ВК."

        if lower.startswith("!размут"):
            remove_moderation(peer_id, target, "mute")
            return f"🔊 Мут ID {target} снят."

        if lower.startswith("!бан"):
            add_moderation(peer_id, target, "ban")
            try:
                remove_from_chat(api, peer_id, target)
            except Exception as error:
                return f"Бан записан, но удалить участника не удалось: {error}"
            return f"⛔ ID {target} удалён из беседы и внесён в список бана Chapman."

        if lower.startswith("!разбан"):
            remove_moderation(peer_id, target, "ban")
            return f"✅ ID {target} удалён из списка бана Chapman."

        if lower.startswith("!кик"):
            try:
                if not remove_from_chat(api, peer_id, target):
                    return "Эта команда работает только в групповых беседах."
                return f"👢 ID {target} удалён из беседы."
            except Exception as error:
                return f"Не удалось выполнить кик: {error}"

    # Управление должностями
    if lower.startswith("!роль создать "):
        if user_id != DIRECTOR_ID:
            return "⛔ Только генеральный директор может создавать должности."

        name = command[len("!роль создать "):].strip()

        if not name or len(name) > 60:
            return "Укажи название до 60 символов."

        if name.lower() == "генеральный директор":
            return "Эта должность уже закреплена."

        try:
            with connect_db() as db:
                db.execute("""
                    INSERT INTO roles(peer_id, name, rank, is_default)
                    VALUES (?, ?, 10, 0)
                """, (peer_id, name))
            return f"✅ Должность «{name}» создана."
        except sqlite3.IntegrityError:
            return "Такая должность уже существует."

    if lower.startswith("!роль выдать "):
        if get_rank(peer_id, user_id) < 90:
            return "⛔ Недостаточно прав."

        parts = command.split(maxsplit=3)
        if len(parts) < 4 or not parts[2].isdigit():
            return "Формат: !роль выдать ID Название"

        target = int(parts[2])
        role_name = parts[3].strip()

        if target == DIRECTOR_ID:
            return "Нельзя менять должность генерального директора."

        with connect_db() as db:
            role = db.execute("""
                SELECT name, rank FROM roles
                WHERE peer_id = ? AND name = ?
            """, (peer_id, role_name)).fetchone()

        if not role:
            return "Должность не найдена. Напиши !роли."

        if get_rank(peer_id, user_id) <= role[1]:
            return "⛔ Нельзя выдавать должность равного или большего ранга."

        assign_role(peer_id, target, role[0])
        return f"✅ Должность «{role[0]}» выдана ID {target}."

    if lower.startswith("!роль снять "):
        if get_rank(peer_id, user_id) < 90:
            return "⛔ Недостаточно прав."

        parts = command.split()
        if len(parts) != 3 or not parts[2].isdigit():
            return "Формат: !роль снять ID"

        target = int(parts[2])
        if target == DIRECTOR_ID:
            return "Нельзя снять должность генерального директора."

        remove_roles(peer_id, target)
        return f"✅ Должности ID {target} сняты."

    if lower.startswith("!роль удалить "):
        if user_id != DIRECTOR_ID:
            return "⛔ Только генеральный директор может удалять должности."

        name = command[len("!роль удалить "):].strip()

        with connect_db() as db:
            role = db.execute("""
                SELECT is_default FROM roles
                WHERE peer_id = ? AND name = ?
            """, (peer_id, name)).fetchone()

            if not role:
                return "Такой должности нет."

            if role[0]:
                return "Стандартные должности удалять нельзя."

            db.execute("""
                DELETE FROM assignments
                WHERE peer_id = ? AND role_name = ?
            """, (peer_id, name))

            db.execute("""
                DELETE FROM roles
                WHERE peer_id = ? AND name = ?
            """, (peer_id, name))

        return f"✅ Должность «{name}» удалена."

    return "Неизвестная команда. Напиши !помощь"


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/health"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Chapman is running!")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


def run_bot():
    vk = vk_api.VkApi(token=TOKEN)
    api = vk.get_api()
    longpoll = VkBotLongPoll(vk, GROUP_ID)

    print("Chapman подключён к VK!")

    for event in longpoll.listen():
        try:
            if event.type != VkBotEventType.MESSAGE_NEW:
                continue

            message = event.object.message
            user_id = int(message.get("from_id", 0))
            peer_id = int(message.get("peer_id", 0))

            if user_id <= 0:
                continue

            answer = handle_command(message, api)

            if answer:
                api.messages.send(
                    peer_id=peer_id,
                    message=answer,
                    random_id=0
                )
                print(f"Ответ отправлен в беседу {peer_id}")

        except Exception as error:
            print("Ошибка обработки:", repr(error))


if __name__ == "__main__":
    init_db()

    threading.Thread(target=run_bot, daemon=True).start()

    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    print(f"Chapman запущен на порту {PORT}")
    server.serve_forever()
 
