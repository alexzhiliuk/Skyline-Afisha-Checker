#!/usr/bin/env python3
"""
Мониторинг афиши SKYLINE Cinema (skyline.by).
Присылает уведомление в Telegram, когда в афише появляется фильм из списка.
Запускать по cron, например раз в 30 минут.
"""

import json
import os
import re
import sys
import tomllib
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ---------------- НАСТРОЙКИ ----------------

# Какие страницы афиши смотреть (Минск; для Речицы добавьте https://skyline.by/rechitsa)
URLS = ["https://skyline.by/afisha/"]

CONFIG_FILE = Path(__file__).with_name("config.toml")

# Telegram (создайте бота через @BotFather, chat_id узнайте у @userinfobot)
TELEGRAM_TOKEN = os.getenv("TG_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TG_CHAT_ID", "")

STATE_FILE = Path(__file__).with_name("skyline_state.json")
TIMEOUT = 20
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9",
}

# ---------------- ЛОГИКА ----------------

MOVIE_HREF = re.compile(r"^https?://skyline\.by(?:/[a-z]+)?/afisha/[^/?#]+/?$")


def normalize(text: str) -> set[str]:
    text = text.lower().replace("ё", "е")
    return set(re.findall(r"[\w]+", text))


def load_watchlist() -> dict[str, list[str]]:
    with CONFIG_FILE.open("rb") as file:
        watchlist = tomllib.load(file).get("watchlist")
    if not isinstance(watchlist, dict):
        raise ValueError("Добавьте секцию [watchlist]")
    for name, aliases in watchlist.items():
        if not name.strip():
            raise ValueError("Название фильма не может быть пустым")
        if not isinstance(aliases, list) or not aliases or not all(
            isinstance(alias, str) and normalize(alias) for alias in aliases
        ):
            raise ValueError(f"Для «{name}» укажите список непустых вариантов названия")
    return watchlist


def fetch_movies(url: str) -> dict[str, str]:
    """Возвращает {ссылка: название} для всех фильмов на странице."""
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    movies: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not href.startswith("http"):
            href = requests.compat.urljoin(url, href)
        if not MOVIE_HREF.match(href):
            continue
        title = a.get_text(" ", strip=True)
        if not title or title.lower() == "подробнее":
            continue
        # если у ссылки несколько текстов, берём самый длинный
        if len(title) > len(movies.get(href, "")):
            movies[href] = title
    return movies


def match(title: str, watchlist: dict[str, list[str]]) -> str | None:
    words = normalize(title)
    for name, aliases in watchlist.items():
        for alias in aliases:
            if normalize(alias) <= words:
                return name
    return None


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"notified": [], "empty_alert_sent": False}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def notify(text: str) -> None:
    print(text)
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": TELEGRAM_CHAT_ID, "text": text, "disable_web_page_preview": False},
            timeout=TIMEOUT,
        ).raise_for_status()
    except requests.RequestException as e:
        print(f"Не удалось отправить в Telegram: {e}", file=sys.stderr)


def main() -> int:
    try:
        watchlist = load_watchlist()
    except (OSError, ValueError) as error:
        print(f"Ошибка чтения {CONFIG_FILE}: {error}", file=sys.stderr)
        return 2

    state = load_state()
    notified = set(state["notified"])
    all_movies: dict[str, str] = {}

    for url in URLS:
        try:
            all_movies.update(fetch_movies(url))
        except requests.RequestException as e:
            print(f"Ошибка загрузки {url}: {e}", file=sys.stderr)

    # Защита от изменения вёрстки: если фильмов 0, предупреждаем один раз
    if not all_movies:
        if not state.get("empty_alert_sent"):
            notify("⚠️ Скрипт мониторинга SKYLINE не нашёл ни одного фильма на странице. "
                   "Возможно, сайт недоступен или изменилась вёрстка.")
            state["empty_alert_sent"] = True
            save_state(state)
        return 1
    state["empty_alert_sent"] = False

    for href, title in all_movies.items():
        name = match(title, watchlist)
        if name and href not in notified:
            notify(f"🎬 В афише SKYLINE появился фильм из вашего списка ({name}):\n{title}\n{href}")
            notified.add(href)

    state["notified"] = sorted(notified)
    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
