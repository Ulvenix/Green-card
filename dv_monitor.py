"""
Мониторинг открытия регистрации на DV-лотерею (грин-карта США).
Скачивает официальные страницы, сравнивает с прошлой версией
и присылает уведомление в Telegram, если что-то изменилось.

Переменные окружения:
  TG_BOT_TOKEN  - токен бота
  TG_CHAT_ID    - ваш chat_id (или id группы/канала)
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import requests

URLS = [
    "https://dvprogram.state.gov/",
    "https://travel.state.gov/content/travel/en/us-visas/immigrate/diversity-visa-program-entry.html",
    "https://travel.state.gov/content/travel/en/us-visas/immigrate/diversity-visa-program-entry/diversity-visa-instructions.html",
    "https://travel.state.gov/content/travel/en/News/visas-news.html",
]

# Слова, которые делают уведомление «срочным»
HOT_PATTERNS = [
    r"DV-?2028",
    r"registration\s+(period|is\s+open|opens|will\s+open)",
    r"entry\s+period",
]

STATE_FILE = Path(__file__).with_name("dv_state.json")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def clean_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()


def fetch(url: str):
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return None, f"HTTP {r.status_code}"
        text = clean_text(r.text)
        if len(text) < 200:
            return None, "пустой ответ"
        return text, None
    except Exception as e:  # noqa: BLE001
        return None, str(e)[:120]


def send_telegram(msg: str) -> None:
    token = os.environ.get("TG_BOT_TOKEN")
    chat = os.environ.get("TG_CHAT_ID")
    if not token or not chat:
        print("[!] TG_BOT_TOKEN / TG_CHAT_ID не заданы. Сообщение:\n" + msg)
        return
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": msg, "disable_web_page_preview": True},
        timeout=30,
    )
    print(f"Telegram ответил: {r.status_code} {r.text[:200]}")


def main() -> int:
    state = json.loads(STATE_FILE.read_text("utf-8")) if STATE_FILE.exists() else {}
    first_run = not state
    alerts = []

    for url in URLS:
        text, err = fetch(url)
        old = state.get(url, {})

        if err:
            # сообщаем об ошибке только один раз, пока она не исчезнет
            if old.get("error") != err and not first_run:
                alerts.append(f"⚠️ Не удалось открыть страницу ({err}):\n{url}")
            state[url] = {**old, "error": err}
            continue

        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        hot = any(re.search(p, text, re.I) for p in HOT_PATTERNS)

        if not first_run and old.get("hash") and old["hash"] != digest:
            prefix = "🚨 ВОЗМОЖНО, ОТКРЫЛАСЬ РЕГИСТРАЦИЯ!" if hot else "🔔 Страница изменилась"
            alerts.append(f"{prefix}\n{url}")
        elif not first_run and hot and not old.get("hot"):
            alerts.append(f"🚨 На странице появилось упоминание DV-2028 / registration:\n{url}")

        state[url] = {"hash": digest, "hot": hot, "error": None}

    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), "utf-8")

    if first_run:
        send_telegram("✅ Мониторинг DV-лотереи запущен. Начальное состояние страниц сохранено.")
    elif os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send_telegram("✅ Проверка связи: мониторинг DV-лотереи работает.")
    for a in alerts:
        send_telegram(a)
    print(f"Готово. Уведомлений: {len(alerts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
