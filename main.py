
import os
import re
import sqlite3
import threading
from types import SimpleNamespace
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
    return sqlite3.connect(DB_PATH, timeout=10)


def init_db():
    with connect_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS roles (
                peer_id INTEGER NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                rank INTEGER NOT NULL,
                is_default INTEGER DEFAULT 0,
                PRIMARY KEY (peer_id, name)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS assignments (
                peer_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role_name TEXT NOT NULL COLLATE NOCASE,
                UNIQUE (peer_id, user_id, role_name)
            )
        """)


def ensure_roles(peer_id):
    with connect_db() as db:
        for name, rank in DEFAULT_ROLES:
            db.execute("""
                INSERT OR IGNORE INTO roles
                (peer_id, name, rank, is_default)
                VALUES (?, ?, ?, 1)
            """, (peer_id, name, rank))


def get_roles(peer_id):
    with connect_db() as db:
        return db.execute(
            "SELECT name, rank FROM roles WHERE peer_id = ? ORDER BY rank DESC",
            (peer_id,)
        ).fetchall()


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
    roles = get_user_roles(peer_id, user_id)
    return max((rank for _, rank in roles), default=0)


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
            (peer_id, user_id, role_name)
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


def handle_command(event, api):
    peer_id = event.peer_id
    user_id = event.user_id
    command = event.text.strip()
    lower = command.lower()

    ensure_roles(peer_id)

    if lower == "!помощь":
        return (
            "🍷 Chapman — команды:\n\n"
            "!помощь\n"
            "!профиль\n"
            "!баланс\n"
            "!работа\n"
            "!роли\n"
            "!админы\n\n"
            "Управление должностями:\n"
            "!роль создать Название\n"
            "!роль выдать ID Название\n"
            "!роль снять ID\n"
            "!роль удалить Название"
        )

    if lower == "!профиль":
        roles = get_user_roles(peer_id, user_id)
        role_text = ", ".join(name for name, _ in roles) or "Нет должности"
        return f"👤 Твой ID: {user_id}\n🏷 Должность: {role_text}"

    if lower == "!баланс":
        return "💰 Твой баланс: 0 монет"

    if lower == "!работа":
        return "💼 Ты заработал 100 монет!"

    if lower == "!роли":
        roles = get_roles(peer_id)
        lines = ["🏷 Должности Chapman:"]
        lines.append("👑 Генеральный директор — 778171723")
        lines.extend(f"• {name}" for name, _ in roles)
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

        for member_id, role_name in members:
            lines.append(f"{role_name}: {member_id}")

        return "\n".join(lines)

    if lower.startswith("!роль создать "):
        if user_id != DIRECTOR_ID:
            return "⛔ Создавать должности может только генеральный директор."

        name = command[len("!роль создать "):].strip()

        if not name or len(name) > 60:
            return "Укажи название должности (до 60 символов)."

        if name.lower() == "генеральный директор":
            return "Эта должность уже закреплена."

        try:
            with connect_db() as db:
                db.execute("""
                    INSERT INTO roles (peer_id, name, rank, is_default)
                    VALUES (?, ?, 10, 0)
                """, (peer_id, name))

            return f"✅ Должность «{name}» создана."

        except sqlite3.IntegrityError:
            return "Такая должность уже существует."

    if lower.startswith("!роль выдать "):
        parts = command.split(maxsplit=3)

        if len(parts) < 4:
            return "Формат: !роль выдать ID Название"

        if not parts[2].isdigit():
            return "Укажи числовой VK ID."

        target_id = int(parts[2])
        role_name = parts[3].strip()

        if target_id == DIRECTOR_ID:
            return "Генеральному директору нельзя выдать другую должность."

        actor_rank = get_rank(peer_id, user_id)

        with connect_db() as db:
            role = db.execute("""
                SELECT name, rank FROM roles
                WHERE peer_id = ? AND name = ?
            """, (peer_id, role_name)).fetchone()

        if not role:
            return "❌ Должность не найдена. Напиши !роли."

        role_name, target_rank = role

        if actor_rank <= target_rank:
            return "⛔ Недостаточно полномочий."

        if actor_rank < 90:
            return "⛔ Выдавать должности могут генеральный директор и его заместитель."

        assign_role(peer_id, target_id, role_name)

        return f"✅ Должность «{role_name}» выдана пользователю {target_id}."

    if lower.startswith("!роль снять "):
        parts = command.split()

        if len(parts) != 3 or not parts[2].isdigit():
            return "Формат: !роль снять ID"

        target_id = int(parts[2])

        if target_id == DIRECTOR_ID:
            return "⛔ Нельзя снять должность генерального директора."

        if get_rank(peer_id, user_id) < 90:
            return "⛔ Недостаточно полномочий."

        remove_roles(peer_id, target_id)

        return f"✅ Должности пользователя {target_id} сняты."

    if lower.startswith("!роль удалить "):
        if user_id != DIRECTOR_ID:
            return "⛔ Удалять должности может только генеральный директор."

        name = command[len("!роль удалить "):].strip()

        with connect_db() as db:
            role = db.execute("""
                SELECT is_default FROM roles
                WHERE peer_id = ? AND name = ?
            """, (peer_id, name)).fetchone()

            if not role:
                return "Такой должности нет."

            if role[0]:
                return "⛔ Стандартные должности удалять нельзя."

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

    def log_message(self, format, *args):
        pass


def run_bot():
    try:
        vk = vk_api.VkApi(token=TOKEN)
        api = vk.get_api()
        longpoll = VkBotLongPoll(vk, GROUP_ID)

        print("Chapman подключён к VK!")

        for event in longpoll.listen():
            try:
                if event.type != VkBotEventType.MESSAGE_NEW:
                    continue

                message = event.object.message

                peer_id = int(message["peer_id"])
                user_id = int(message["from_id"])
                text = message.get("text", "").strip()

                if user_id <= 0 or not text:
                    continue

                print(f"Сообщение от {user_id}: {text}")

                fake_event = SimpleNamespace(
                    peer_id=peer_id,
                    user_id=user_id,
                    text=text
                )

                answer = handle_command(fake_event, api)

                api.messages.send(
                    peer_id=peer_id,
                    message=answer,
                    random_id=0
                )

                print("Ответ отправлен!")

            except Exception as error:
                print("Ошибка обработки команды:", repr(error))

    except Exception as error:
        print("Ошибка подключения VK:", repr(error))
        raise


if __name__ == "__main__":
    init_db()

    threading.Thread(target=run_bot, daemon=True).start()

    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)

    print(f"Chapman запущен на порту {PORT}")

    server.serve_forever()
