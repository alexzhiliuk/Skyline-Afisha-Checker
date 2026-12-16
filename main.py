#!/usr/bin/env python3
"""
Мониторинг афиш SKYLINE Cinema и mooon.
Присылает уведомление в Telegram, когда в афише появляется фильм из списка.
Запускать по cron, например раз в 30 минут.
"""

import json
import os
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ---------------- НАСТРОЙКИ ----------------

# Какие страницы афиши смотреть (Минск; для Речицы добавьте https://skyline.by/rechitsa)
URLS = ["https://skyline.by/afisha/"]

MINSK = ZoneInfo("Europe/Minsk")
MOOON_API = "https://rest.mooon.by/apigateway/events/selections"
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


def fetch_skyline_movies() -> dict[str, str]:
    movies = {}
    for url in URLS:
        try:
            movies.update(fetch_movies(url))
        except requests.RequestException as error:
            print(f"Ошибка загрузки {url}: {error}", file=sys.stderr)
    return movies


def mooon_sales_open(event: dict, now: datetime) -> bool:
    # Статусы mooon для подтверждённых сеансов, премьер и спецпроектов.
    if event.get("status") not in (2, 5, 6) or event.get("available") is not True:
        return False
    shows = event.get("shows")
    if event.get("showsPresent") is not True or not isinstance(shows, list):
        return False
    for show in shows:
        if not isinstance(show, dict) or show.get("cityId") != 1:
            continue
        try:
            # Как и сайт, читаем часы в endSaleTime как минские, несмотря на суффикс Z.
            deadline = datetime.fromisoformat(show.get("endSaleTime")).replace(tzinfo=MINSK)
        except (ValueError, TypeError):
            continue
        if now < deadline:
            return True
    return False


def fetch_mooon_movies() -> dict[str, str]:
    """Повторяет запрос вкладки «Скоро» для Минска."""
    today = datetime.now(MINSK).date().isoformat()
    response = requests.post(
        MOOON_API,
        json={"filters": {"cityId": 1, "date": today, "dateAfter": today, "premiere": 1}},
        headers=HEADERS,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    selections = response.json()
    if not isinstance(selections, list):
        raise ValueError("Ожидался список подборок mooon")
    for selection in selections:
        if not isinstance(selection, dict) or selection.get("id") != 1:
            continue
        events = selection.get("events")
        if not isinstance(events, list):
            raise ValueError("Нет списка событий mooon")
        movies = {}
        now = datetime.now(MINSK)
        valid_events = 0
        for event in events:
            if not isinstance(event, dict):
                continue
            event_id, title = event.get("id"), event.get("title")
            if type(event_id) is int and isinstance(title, str) and title.strip():
                valid_events += 1
                if mooon_sales_open(event, now):
                    movies[f"https://mooon.by/afisha/events/{event_id}"] = title.strip()
        if not valid_events:
            raise ValueError("Пустая афиша mooon")
        return movies
    raise ValueError("Нет подборки «Все» в ответе mooon")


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
    return {"notified": []}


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
    alerts = state.setdefault("empty_alerts", {})
    alerts.setdefault("SKYLINE", state.pop("empty_alert_sent", False))
    sources = {"SKYLINE": fetch_skyline_movies, "mooon": fetch_mooon_movies}
    failed = False
    for source, fetch in sources.items():
        try:
            movies = fetch()
        except (requests.RequestException, ValueError) as error:
            print(f"Ошибка загрузки {source}: {error}", file=sys.stderr)
            movies = None

        if movies is None or (source == "SKYLINE" and not movies):
            failed = True
            if not alerts.get(source):
                notify(f"⚠️ В афише {source} не найдено ни одного фильма. "
                       "Возможно, сайт недоступен или изменился формат данных.")
            alerts[source] = True
            continue

        alerts[source] = False
        for href, title in movies.items():
            name = match(title, watchlist)
            key = f"sale:{href}" if source == "mooon" else href
            if not name or key in notified:
                continue
            if source == "mooon":
                notify(f"🎟 В mooon можно купить билеты на фильм из вашего списка ({name}):\n{title}\n{href}")
            else:
                notify(f"🎬 В афише {source} появился фильм из вашего списка ({name}):\n{title}\n{href}")
            notified.add(key)

    state["notified"] = sorted(notified)
    save_state(state)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
