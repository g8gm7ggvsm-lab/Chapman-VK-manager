
import os
import vk_api
from vk_api.longpoll import VkLongPoll, VkEventType

TOKEN = os.getenv("VK_TOKEN")

if not TOKEN:
    raise RuntimeError("Не задан VK_TOKEN")

vk = vk_api.VkApi(token=TOKEN)
api = vk.get_api()
longpoll = VkLongPoll(vk)

print("Chapman запущен!")

for event in longpoll.listen():
    if event.type == VkEventType.MESSAGE_NEW and event.to_me:
        text = event.text.lower().strip()

        if text == "!помощь":
            answer = "🍀 Chapman — команды:\n!профиль\n!баланс\n!работа\n!админы"
        elif text == "!профиль":
            answer = f"👤 Твой ID: {event.user_id}"
        elif text == "!баланс":
            answer = "💰 Твой баланс: 0 монет"
        elif text == "!работа":
            answer = "💼 Ты заработал 100 монет!"
        elif text == "!админы":
            answer = "👑 Администрация Chapman"
        else:
            answer = "Неизвестная команда. Напиши !помощь"

        api.messages.send(
            peer_id=event.peer_id,
            message=answer,
            random_id=0
        )
