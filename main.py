
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import vk_api
from vk_api.longpoll import VkLongPoll, VkEventType

TOKEN = os.getenv("VK_TOKEN")
PORT = int(os.getenv("PORT", "8080"))

if not TOKEN:
    raise RuntimeError("Не задан VK_TOKEN")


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
    vk = vk_api.VkApi(token=TOKEN)
    api = vk.get_api()
    longpoll = VkLongPoll(vk)

    print("Chapman VK-бот запущен!")

    for event in longpoll.listen():
        if event.type == VkEventType.MESSAGE_NEW and event.to_me:
            command = event.text.lower().strip()

            if command == "!помощь":
                answer = (
                    "🍀 Chapman — команды:\n"
                    "!профиль\n"
                    "!баланс\n"
                    "!работа\n"
                    "!админы"
                )
            elif command == "!профиль":
                answer = f"👤 Твой ID: {event.user_id}"
            elif command == "!баланс":
                answer = "💰 Твой баланс: 0 монет"
            elif command == "!работа":
                answer = "💼 Ты заработал 100 монет!"
            elif command == "!админы":
                answer = "👑 Администрация Chapman"
            else:
                answer = "Неизвестная команда. Напиши !помощь"

            api.messages.send(
                peer_id=event.peer_id,
                message=answer,
                random_id=0
            )


if __name__ == "__main__":
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    bot_thread.start()

    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    print(f"Chapman web server запущен на порту {PORT}")
    server.serve_forever()
