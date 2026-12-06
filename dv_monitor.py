"""
Мониторинг открытия регистрации на DV-лотерею (грин-карта США).

Два источника:
  1) официальные страницы Госдепа (могут блокировать GitHub -> HTTP 403)
  2) новости через Google News RSS (запасной канал, работает с GitHub)

Переменные окружения:
  TG_BOT_TOKEN  - токен бота
  TG_CHAT_ID    - ваш chat_id
"""
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

try:  # имитация настоящего браузера, если библиотека установлена
    from curl_cffi import requests as cffi_requests
except Exception:  # noqa: BLE001
    cffi_requests = None

URLS = [
    "https://dvprogram.state.gov/",
    "https://travel.state.gov/content/travel/en/us-visas/immigrate/diversity-visa-program-entry.html",
    "https://travel.state.gov/content/travel/en/us-visas/immigrate/diversity-visa-program-entry/diversity-visa-instructions.html",
    "https://travel.state.gov/content/travel/en/News/visas-news.html",
]

NEWS_QUERY = '"diversity visa" OR "DV-2028" OR "green card lottery" OR "visa lottery"'
NEWS_URL = (
    "https://news.google.com/rss/search?q="
    + quote(NEWS_QUERY)
    + "+when:7d&hl=en-US&gl=US&ceid=US:en"
)

# Слова на странице, которые делают уведомление «срочным»
HOT_PATTERNS = [
    r"DV-?2028",
    r"registration\s+(period|is\s+open|opens|will\s+open)",
    r"entry\s+period",
]
# Заголовок новости, похожий на «регистрация открылась»
NEWS_HOT = re.compile(
    r"(registration|entry|applications?).{0,40}(open|opens|opened|begin|begins|start|starts)"
    r"|(open|opens|opened|begin|begins|start|starts).{0,40}(registration|entry|applications?)",
    re.I,
)

STATE_FILE = Path(__file__).with_name("dv_state.json")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def http_get(url: str):
    if cffi_requests is not None:
        try:
            return cffi_requests.get(url, impersonate="chrome", timeout=30)
        except Exception as e:  # noqa: BLE001
            print(f"curl_cffi не сработал ({str(e)[:80]}), пробую requests")
    return requests.get(url, headers=HEADERS, timeout=30)


def clean_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()


def fetch(url: str):
    try:
        r = http_get(url)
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


def fetch_news():
    """Возвращает (список {title, link}, ошибка)."""
    try:
        r = requests.get(NEWS_URL, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return [], f"HTTP {r.status_code}"
        root = ET.fromstring(r.content)
        items = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            if title and link:
                items.append({"title": title, "link": link})
        return items, None
    except Exception as e:  # noqa: BLE001
        return [], str(e)[:120]


def main() -> int:
    state = json.loads(STATE_FILE.read_text("utf-8")) if STATE_FILE.exists() else {}
    first_run = not state
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    alerts = []

    # ---- 1. Официальные страницы ----
    ok_pages = 0
    for url in URLS:
        text, err = fetch(url)
        old = state.get(url, {})

        if err:
            if old.get("error") != err and old.get("hash"):
                alerts.append(f"⚠️ Страница перестала открываться ({err}):\n{url}")
            state[url] = {**old, "error": err}
            continue

        ok_pages += 1
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        hot = any(re.search(p, text, re.I) for p in HOT_PATTERNS)

        if old.get("hash") and old["hash"] != digest:
            prefix = "🚨 ВОЗМОЖНО, ОТКРЫЛАСЬ РЕГИСТРАЦИЯ!" if hot else "🔔 Страница изменилась"
            alerts.append(f"{prefix}\n{url}")
        elif old.get("hash") and hot and not old.get("hot"):
            alerts.append(f"🚨 На странице появилось упоминание DV-2028 / registration:\n{url}")

        state[url] = {"hash": digest, "hot": hot, "error": None}

    # ---- 2. Новости (запасной канал) ----
    news, news_err = fetch_news()
    seen = state.get("_news_seen")
    news_seeded = seen is not None
    seen = list(seen or [])
    new_items = [n for n in news if n["link"] not in seen]
    if news_seeded:  # при первом запуске только запоминаем, чтобы не засыпать
        for n in new_items[:5]:
            icon = "🚨" if NEWS_HOT.search(n["title"]) else "📰"
            alerts.append(f"{icon} {n['title']}\n{n['link']}")
    seen = (seen + [n["link"] for n in new_items])[-300:]
    if not news_err:
        state["_news_seen"] = seen

    # ---- 3. «Пульс» раз в сутки (заодно не даёт GitHub отключить расписание) ----
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    heartbeat = None
    if now.hour >= 6 and state.get("_heartbeat") != today:
        state["_heartbeat"] = today
        heartbeat = (
            f"💚 Мониторинг DV жив. Страниц Госдепа доступно: {ok_pages}/{len(URLS)}. "
            f"Новости: {'ок' if not news_err else 'ошибка ' + news_err}."
        )

    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), "utf-8")

    if first_run:
        send_telegram("✅ Мониторинг DV-лотереи запущен. Начальное состояние сохранено.")
    elif manual:
        send_telegram(
            f"✅ Проверка связи. Страниц Госдепа доступно: {ok_pages}/{len(URLS)}. "
            f"Новости: {'ок' if not news_err else 'ошибка ' + news_err}."
        )
    elif heartbeat:
        send_telegram(heartbeat)
    for a in alerts:
        send_telegram(a)
    print(f"Готово. Страниц ок: {ok_pages}/{len(URLS)}, новости: {news_err or 'ок'}, уведомлений: {len(alerts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
