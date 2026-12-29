"""Следит за графиком отключений ДТЭК или ЦЕК для одного адреса и сообщает об изменениях.

Источник ЦЕК (cek.dp.ua) — модуль cek.py рядом: обычные HTTP-запросы, без браузера.
Выбирается полем "source": "cek" в settings.json или флагом --cek в консоли.

Данные берутся прямо с сайта ДТЭК через соседний проект dtek_parser (dtek_parser):
он открывает сайт в браузере (Edge или свой Chromium), находит чергу по адресу, текущий статус
дома, экстренные отключения по городу и оповещение сайта. Он запускается отдельным процессом
своим Python из dtek_parser\\.venv, поэтому здесь нужна только стандартная библиотека.

Запуск:  python dtek_monitor.py "Дніпро, Калинова, 116"          следить, проверка каждые 5 минут
         python dtek_monitor.py "Дніпро, Калинова, 116" --once   показать один раз
         (без адреса берётся адрес из settings.json)
Путь к dtek_parser можно задать переменной окружения DTEK_PARSER_DIR.
В собранном .exe (папка res) dtek_parser упакован внутрь, а Chromium лежит в res\\browser;
DTEK_BROWSER=edge|chromium принудительно выбирает браузер (по умолчанию Edge, затем Chromium).
"""
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

DEFAULT_INTERVAL_MIN = 5  # как часто проверять сайт; переопределяется полем "interval_min" в settings.json
MIN_INTERVAL_MIN = 1  # каждая проверка открывает браузер на несколько секунд — чаще не нужно
PARSER_TIMEOUT_SEC = 180
# в собранном .exe __file__ указывает во временную папку — считаем пути от самого .exe
BASE_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
PARSER_DIR = Path(os.environ.get("DTEK_PARSER_DIR") or BASE_DIR.parent / "dtek_parser")
SETTINGS_FILE = BASE_DIR / "settings.json"
BROKEN_SETTINGS_COPY = BASE_DIR / "settings.broken.json"  # копия испорченного файла перед перезаписью
SOURCES = {"dtek": "ДТЕК", "cek": "ЦЕК"}  # поле "source" в settings.json → название в окне и уведомлениях

SYMBOLS = {"on": " ", "off": "█", "maybe": "░"}
LEGEND = "█ світла немає  ░ можливе вимкнення  порожньо — світло є (кожен символ — 30 хв)"


class FetchError(RuntimeError):
    """kind: 'address' — адрес не найден/неоднозначен (повтор не поможет), 'site' — сеть/антибот/сбой."""

    def __init__(self, message, kind="site"):
        super().__init__(message)
        self.kind = kind


def slot_state(row, slot):
    """Состояние получаса slot (0..47) по значению часа: yes/no/first/second/maybe/mfirst/msecond."""
    v, half = row.get(str(slot // 2 + 1), "yes"), slot % 2
    if v == "no" or (v == "first" and half == 0) or (v == "second" and half == 1):
        return "off"
    if v == "maybe" or (v == "mfirst" and half == 0) or (v == "msecond" and half == 1):
        return "maybe"
    return "on"


def _hhmm(slot):
    return f"{slot // 2:02d}:{'30' if slot % 2 else '00'}"


def _ranges(row, state):
    states = [slot_state(row, s) for s in range(48)]
    out, i = [], 0
    while i < 48:
        j = i
        while j < 48 and states[j] == states[i]:
            j += 1
        if states[i] == state:
            out.append(f"{_hhmm(i)}-{'24:00' if j == 48 else _hhmm(j)}")
        i = j
    return out


def hours_off(row):
    """'04:00-10:30, 13:00-19:30' (+ '; можливо …') — с точностью до получаса."""
    off, maybe = _ranges(row, "off"), _ranges(row, "maybe")
    return (", ".join(off) or "відключень немає") + (f"; можливо {', '.join(maybe)}" if maybe else "")


def _run_bundled(address):
    """Собранный .exe: dtek_parser и Playwright упакованы внутрь, свой Chromium лежит в папке browser рядом."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BASE_DIR / "browser"))
    from dtek_parser import SiteError, lookup
    from dtek_parser.address import AddressError
    try:
        return lookup(address, browser=os.environ.get("DTEK_BROWSER", "auto"))
    except AddressError as e:
        raise FetchError(str(e), "address")
    except SiteError as e:
        raise FetchError(str(e))
    except Exception as e:  # сеть/таймауты Playwright
        raise FetchError(f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}")


def read_settings(path=SETTINGS_FILE):
    """→ (настройки, ошибка). Файла нет — ({}, None): обычный первый запуск.
    Файл есть, но это не JSON-объект (лишняя запятая, кавычка и т. п.) — ({}, текст ошибки)."""
    try:
        s = json.loads(path.read_text(encoding="utf-8-sig"))  # -sig: Блокнот иногда добавляет BOM
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return {}, f"Файл {path.name} пошкоджено ({e})"
    if not isinstance(s, dict):
        return {}, f"Файл {path.name} пошкоджено (очікувалось {{...}})"
    return s, None


def interval_sec(minutes):
    """'interval_min' из settings.json → секунды; мусор или отсутствие — значение по умолчанию."""
    try:
        minutes = float(minutes)
    except (TypeError, ValueError):
        minutes = DEFAULT_INTERVAL_MIN
    if minutes != minutes:  # NaN
        minutes = DEFAULT_INTERVAL_MIN
    return round(max(minutes, MIN_INTERVAL_MIN) * 60)


def run_parser(address):
    """Запускает dtek_parser и возвращает его JSON (поля описаны в README dtek_parser)."""
    if getattr(sys, "frozen", False):
        return _run_bundled(address)
    py = PARSER_DIR / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        raise FetchError(f"Не знайдено dtek_parser: {py}. Вкажіть шлях у змінній DTEK_PARSER_DIR.")
    try:
        p = subprocess.run([str(py), "-m", "dtek_parser", address], cwd=PARSER_DIR, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=PARSER_TIMEOUT_SEC,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # без мигающей консоли
    except subprocess.TimeoutExpired:
        raise FetchError(f"Сайт ДТЕК не відповів за {PARSER_TIMEOUT_SEC} с")
    try:
        result = json.loads(p.stdout)
    except ValueError:
        raise FetchError(f"dtek_parser завершився з кодом {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}")
    if "error" in result:
        raise FetchError(result["error"], result.get("error_kind", "site"))
    return result


def to_state(result, query):
    """Ответ dtek_parser → состояние, с которым работают окно и консоль."""
    group = result.get("group")
    days = {}
    for key in ("today", "tomorrow"):
        day = (result.get("schedule") or {}).get(key)
        if day is None:
            continue  # ДТЭК ещё не опубликовал этот день
        g = (day.get("groups") or {}).get(group) or {}
        days[date.fromisoformat(day["date"]).strftime("%d.%m.%Y")] = g.get("slots") if g.get("available") else None
    return {
        "query": query,
        "address": result.get("address") or query,
        "queue": group,
        "queue_name": result.get("group_name") or group,
        "days": days,
        "updated": result.get("schedule_updated"),
        "info_updated": result.get("info_updated"),
        "city_notice": result.get("city_notice"),
        "address_notice": result.get("address_notice"),  # ЦЕК: сообщения именно про этот адрес
        "emergency": bool(result.get("emergency")),
        "current": result.get("current") or {},
    }


def run_cek(address):
    """Графики ЦЕК (cek.py). Разбор адреса — общий с dtek_parser, поэтому он должен импортироваться."""
    if not getattr(sys, "frozen", False) and str(PARSER_DIR) not in sys.path:
        sys.path.insert(0, str(PARSER_DIR))
    import cek
    from dtek_parser.address import AddressError
    try:
        return cek.lookup(address)
    except AddressError as e:
        raise FetchError(str(e), "address")
    except cek.CekError as e:
        raise FetchError(str(e), e.kind)
    except Exception as e:  # неожиданный формат страницы — повторим позже
        raise FetchError(f"ЦЕК: {type(e).__name__}: {e}")


def fetch(address, source="dtek"):
    state = to_state(run_cek(address) if source == "cek" else run_parser(address), address)
    state["source"] = source
    return state


def city_text(city):
    if not city:
        return ""
    return (f"По місту: {city.get('reason') or 'відключення'}"
            + (f", з {city['start']}" if city.get("start") else "") + (f" до {city['end']}" if city.get("end") else ""))


def outage_text(cur):
    """Отключение именно по этому дому (аварийные/плановые работы), если сайт его показывает."""
    if not cur.get("outage"):
        return ""
    return (f"За адресою немає світла: {cur.get('reason') or 'причина не вказана'}"
            + (f", з {cur['start']}" if cur.get("start") else "")
            + (f", відновлення до {cur['estimated_end']}" if cur.get("estimated_end") else ""))


def render(s):
    lines = [f"{s['address']} | {s['queue_name'] or 'черга не вказана'} | "
             f"оновлено {SOURCES.get(s.get('source'), 'ДТЕК')}: {s['updated']}"]
    if s["emergency"]:
        lines.append("!!! ЕКСТРЕНІ ВІДКЛЮЧЕННЯ — графіки зараз не діють")
    for extra in (outage_text(s["current"]), city_text(s["city_notice"]), s.get("address_notice")):
        if extra:
            lines.append(f"!!! {extra}")
    lines.append("      " + "".join(f"{h:02d}" for h in range(24)))
    for day, row in s["days"].items():
        if not row:
            lines.append(f"{day[:5]} даних немає")
            continue
        cells = "".join(SYMBOLS[slot_state(row, i)] for i in range(48))
        lines.append(f"{day[:5]} |{cells}|  без світла: {hours_off(row)}")
    if len(s["days"]) < 2:
        lines.append("Графік на завтра ще не опубліковано")
    lines.append(LEGEND)
    return "\n".join(lines)


def diff(old, new):
    out = []
    if old["emergency"] != new["emergency"]:
        out.append("Екстрені відключення: графіки не діють" if new["emergency"] else "Екстрені відключення скасовано")
    if outage_text(old["current"]) != outage_text(new["current"]):
        out.append(outage_text(new["current"]) or "Відключення за адресою завершено")
    if city_text(old["city_notice"]) != city_text(new["city_notice"]):
        out.append(city_text(new["city_notice"]) or "Загальне відключення по місту знято")
    if old.get("address_notice") != new.get("address_notice"):
        out.append(f"За адресою: {new['address_notice']}" if new.get("address_notice") else "Повідомлення за адресою знято")
    for day, row in new["days"].items():
        prev = old["days"].get(day)
        if row and prev != row:
            out.append(f"{day}: {'новий графік' if not prev else 'графік змінено'}, без світла {hours_off(row)}")
        elif prev and not row:
            out.append(f"{day}: графік зник з сайту")
    return out


# ID программы для Windows: по нему уведомления получают название и значок из ярлыка в меню «Пуск»
# (ярлык создаёт окно программы, dtek_gui.register_app_id)
APP_ID = "DTEK.Schedule.App"


def show_toast(title, text, app_id=APP_ID):
    """Уведомление Windows (toast) напрямую через WinRT — без запуска PowerShell, на который реагируют антивирусы.
    Нужны пакеты winrt-Windows.UI.Notifications и winrt-Windows.Data.Xml.Dom. Возвращает False, если не вышло."""
    try:
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import ToastNotification, ToastNotificationManager
        doc = XmlDocument()
        doc.load_xml(f'<toast><visual><binding template="ToastGeneric"><text>{escape(title.upper())}</text>'
                     f"<text>{escape(text)}</text></binding></visual></toast>")
        ToastNotificationManager.create_toast_notifier(app_id).show(ToastNotification(doc))
        return True
    except Exception:  # нет пакетов winrt или Windows отказала
        return False


def notify(title, text):
    """Всплывающее уведомление Windows; если не вышло — звуковой сигнал."""
    if not show_toast(title, text):
        print("\a", end="", flush=True)


def self_check():
    assert interval_sec(10) == 600 and interval_sec("2.5") == 150 and interval_sec(None) == 300
    assert interval_sec(0) == 60 and interval_sec("abc") == 300 and interval_sec(float("nan")) == 300
    assert hours_off({"1": "no", "2": "first", "3": "yes", "24": "second"}) == "00:00-01:30, 23:30-24:00"
    assert hours_off({"5": "maybe"}) == "відключень немає; можливо 04:00-05:00"
    assert hours_off({}) == "відключень немає"
    base = {"emergency": False, "current": {}, "city_notice": None}
    a = {**base, "days": {"27.11.2026": {"1": "no"}}}
    b = {**base, "days": {"27.11.2026": {"1": "yes"}, "28.11.2026": {"1": "no"}}}
    assert len(diff(a, b)) == 2 and diff(a, a) == []
    assert diff(a, {**a, "address_notice": "Окремий графік (1 черга)"}) == ["За адресою: Окремий графік (1 черга)"]
    assert diff(a, {**base, "days": {"27.11.2026": None}}) == ["27.11.2026: графік зник з сайту"]
    assert diff(a, {**a, "emergency": True}) == ["Екстрені відключення: графіки не діють"]
    parsed = {"address": "м. Дніпро, вул. Калинова, 116", "group": "GPV14.1", "group_name": "Черга 14.1",
              "emergency": True, "current": {"outage": False},
              "schedule": {"today": {"date": "2026-11-27", "groups": {"GPV14.1": {"available": True, "slots": {"1": "no"}}}},
                           "tomorrow": None}}
    s = to_state(parsed, "Дніпро, Калинова, 116")
    assert s["days"] == {"27.11.2026": {"1": "no"}} and s["emergency"] and s["queue"] == "GPV14.1"
    import cek
    cek.self_check()
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "settings.json"
        assert read_settings(p) == ({}, None)  # файла нет — не ошибка
        p.write_text('﻿{"address": "a"}', encoding="utf-8")  # BOM от Блокнота
        assert read_settings(p) == ({"address": "a"}, None)
        p.write_text('{"address": "a",}', encoding="utf-8")  # лишняя запятая
        assert read_settings(p)[0] == {} and "пошкоджено" in read_settings(p)[1]
        p.write_text("[1, 2]", encoding="utf-8")
        assert read_settings(p)[1]


def main():
    self_check()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    settings, error = read_settings()
    if error:  # консоль файл не пишет — достаточно предупредить
        print(f"Увага: {error}. Використовую налаштування за замовчуванням.", flush=True)
    address = args[0] if args else settings.get("address")
    source = "cek" if "--cek" in sys.argv else settings.get("source") if settings.get("source") in SOURCES else "dtek"
    interval = interval_sec(settings.get("interval_min"))
    if not address:
        sys.exit('Вкажіть адресу: python dtek_monitor.py "Дніпро, Калинова, 116"')
    prev = None
    while True:
        now = datetime.now().strftime("%H:%M:%S")
        try:
            cur = fetch(address, source)
            if prev is None:
                print(f"[{now}]\n{render(cur)}\n", flush=True)
            elif changes := diff(prev, cur):
                print(f"[{now}] ЗМІНИ:\n  " + "\n  ".join(changes) + f"\n{render(cur)}\n", flush=True)
                notify(f"{SOURCES[source]}: графік змінився", "; ".join(changes)[:250])
            else:
                print(f"[{now}] без змін", flush=True)
            prev = cur
        except FetchError as e:
            print(f"[{now}] помилка: {e}", flush=True)
            if e.kind == "address":
                sys.exit(1)  # повтор не поможет — нужно исправить адрес
        if "--once" in sys.argv:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
