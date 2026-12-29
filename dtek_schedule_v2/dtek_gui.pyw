"""Окно с графиком отключений ДТЭК + иконка в трее.

Крестик закрывает программу, «свернуть» — уводит в трей. Запускается только одна копия. Трей: ЛКМ — открыть окно, ПКМ — пауза / выход.
Запуск: двойной щелчок по файлу или  pythonw dtek_gui.pyw
Нужно:  pip install pystray pillow
"""
import ctypes
import json
import math
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
import webbrowser
import uuid
import winreg
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import font as tkfont, messagebox

import pystray
from PIL import Image, ImageDraw, ImageTk

from dtek_monitor import (APP_ID, BROKEN_SETTINGS_COPY, DEFAULT_INTERVAL_MIN, SETTINGS_FILE, SOURCES, FetchError,
                          city_text, diff, fetch, hours_off, interval_sec, outage_text, read_settings, show_toast,
                          slot_state)

RETRY_SEC = 30  # как часто пробовать снова, пока нет интернета
DTEK_SITE = "https://www.dtek-dnem.com.ua/ua/shutdowns"
SITES = {"dtek": DTEK_SITE, "cek": "https://cek.dp.ua/index.php/cpojivaham/pobutovi-spozhyvachi/viznachennya-chergy.html"}
APP_NAME = "ДТЕК — графік відключень"
# ключ, подпись галочки, событие (включение/отключение), за сколько минут, включено по умолчанию
REMINDERS = [
    ("on30", "За 30 хвилин до увімкнення світла", "on", 30, False),
    ("on15", "За 15 хвилин до увімкнення світла", "on", 15, False),
    ("off30", "За 30 хвилин до вимкнення світла", "off", 30, True),
    ("off15", "За 15 хвилин до вимкнення світла", "off", 15, True),
]
# прочие уведомления: ключ, подпись галочки, включено по умолчанию
EVENTS = [
    ("emergency", "Про введення та скасування екстрених відключень", True),
]
DEFAULT_NOTIFY = {key: default for key, _, _, _, default in REMINDERS} | {key: default for key, _, default in EVENTS}
# строки diff(), относящиеся к экстренным отключениям: их показывает отдельное уведомление «emergency»
EMERGENCY_LINES = ("Екстрені відключення", "По місту", "Загальне відключення по місту")


def load_settings():
    s = read_settings()[0]  # файла нет или он испорчен — берём настройки по умолчанию (об ошибке скажет App)
    n = s.get("notify") if isinstance(s.get("notify"), dict) else {}
    theme = s.get("theme")
    return {"address": str(s.get("address") or "").strip(),
            "source": s.get("source") if s.get("source") in SOURCES else "dtek",  # чьи графики: ДТЕК или ЦЕК
            "interval_min": s.get("interval_min", DEFAULT_INTERVAL_MIN),  # проверяет interval_sec()
            "theme": theme if theme in ("auto", "light", "dark") else "auto",
            "notify": {k: bool(n.get(k, v)) for k, v in DEFAULT_NOTIFY.items()}}


def save_settings(s):
    if read_settings()[1]:  # испорченный файл не теряем: его содержимое может пригодиться, чтобы восстановить настройки
        shutil.copyfile(SETTINGS_FILE, BROKEN_SETTINGS_COPY)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)  # сначала во временный файл, чтобы не испортить настройки при сбое


STATE_TEXT = {"on": "світло є", "off": "світла немає", "maybe": "можливе вимкнення"}

# Цвета окна. Светлая тема — системные цвета Windows (окно выглядит как раньше); on/off/maybe — ячейки графика.
THEMES = {
    "light": {
        "bg": "SystemButtonFace", "fg": "SystemWindowText", "muted": "#555555", "empty": "#777777",
        "chart_bg": "#fafafa", "grid": "#bdbdbd", "border": "#9e9e9e",
        "on": "#ffffff", "off": "#37474f", "maybe": "#ffca28",
        "red": "#b71c1c", "green": "#2e7d32", "orange": "#e65100", "blue": "#1565c0", "marker": "#ff1744",
        "field": "SystemWindow", "button": "SystemButtonFace", "active": "SystemButtonFace",
    },
    "dark": {
        "bg": "#202020", "fg": "#e6e6e6", "muted": "#a0a0a0", "empty": "#8a8a8a",
        "chart_bg": "#2b2b2b", "grid": "#4a4a4a", "border": "#5f5f5f",
        "on": "#dcdcdc", "off": "#101418", "maybe": "#ffca28",
        "red": "#ef5350", "green": "#66bb6a", "orange": "#ffa726", "blue": "#64b5f6", "marker": "#ff1744",
        "field": "#2b2b2b", "button": "#333333", "active": "#404040",
    },
}


def windows_dark_mode():
    """Тёмный ли режим приложений в Windows (Параметры → Персонализация → Цвета)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def dark_title_bar(window, dark=True):
    """Тёмная/светлая полоса заголовка окна Windows (DWMWA_USE_IMMERSIVE_DARK_MODE = 20, Windows 10 20H1+)."""
    try:
        window.update_idletasks()
        hwnd = int(window.wm_frame(), 16)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(int(dark))), ctypes.sizeof(ctypes.c_int))
        # перерисовать рамку сразу (SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED)
        ctypes.windll.user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x20)
    except (OSError, ValueError, AttributeError):
        pass


def current_status(days, now):
    """'Сейчас: света нет, до 11:00' по графику на сегодня (и завтра, если смена после полуночи)."""
    slots = []
    for d in (now, now + timedelta(days=1)):
        row = days.get(d.strftime("%d.%m.%Y"))
        if not row:
            break
        slots += [slot_state(row, i) for i in range(48)]
    cur = now.hour * 2 + now.minute // 30
    if len(slots) <= cur:
        return "Зараз: немає даних на сьогодні", None
    state = slots[cur]
    nxt = next((i for i in range(cur + 1, len(slots)) if slots[i] != state), None)
    if nxt is None:
        return f"Зараз: {STATE_TEXT[state]} (до кінця графіка)", state
    t = datetime(now.year, now.month, now.day) + timedelta(minutes=30 * nxt)
    return f"Зараз: {STATE_TEXT[state]}, до {t:%H:%M}" + (" завтра" if nxt >= 48 else ""), state


def transitions(days, now):
    """[(время, 'on'|'off')] — моменты включения/отключения по графику на сегодня и завтра.
    «Возможно отключение» считаем как свет есть: напоминаем только о точных отключениях."""
    start = datetime(now.year, now.month, now.day)
    off = []
    for d in (start, start + timedelta(days=1)):
        row = days.get(d.strftime("%d.%m.%Y"))
        if not row:
            break
        off += [slot_state(row, i) == "off" for i in range(48)]
    return [(start + timedelta(minutes=30 * i), "off" if off[i] else "on")
            for i in range(1, len(off)) if off[i] != off[i - 1]]


def due_reminders(days, now, notify, fired):
    """Напоминания, время которых наступило (окно 2 мин, чтобы не слать старые после запуска/сна)."""
    due = []
    for t, kind in transitions(days, now):
        for key, _, k, lead, _ in REMINDERS:
            at = t - timedelta(minutes=lead)
            if k == kind and notify.get(key) and at <= now < at + timedelta(minutes=2) and (t, lead) not in fired:
                due.append((t, kind, lead))
    return due


def tray_image(paused, size=64):
    s = size / 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2 * s, 2 * s, 62 * s, 62 * s), fill="#9e9e9e" if paused else "#ffd600")
    d.polygon([(x * s, y * s) for x, y in [(36, 8), (18, 36), (31, 36), (26, 56), (46, 26), (33, 26)]], fill="#263238")
    return img


def theme_toggle_image(dark, size):
    """Значок кнопки темы: в тёмной теме — солнце (включить светлую), в светлой — полумесяц (включить тёмную).
    Рисуется в 4 раза крупнее и уменьшается — так края сглажены."""
    S = size * 4
    c = S / 2
    if dark:
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        color = "#ffca28"
        r = S * 0.2
        d.ellipse((c - r, c - r, c + r, c + r), fill=color)
        for i in range(8):  # 8 лучей
            a = math.radians(i * 45)
            x1, y1 = c + math.cos(a) * r * 1.5, c + math.sin(a) * r * 1.5
            x2, y2 = c + math.cos(a) * r * 2.2, c + math.sin(a) * r * 2.2
            d.line((x1, y1, x2, y2), fill=color, width=round(S * 0.075))
            w = S * 0.0375  # скруглённые концы лучей
            for x, y in ((x1, y1), (x2, y2)):
                d.ellipse((x - w, y - w, x + w, y + w), fill=color)
    else:
        mask = Image.new("L", (S, S), 0)
        d = ImageDraw.Draw(mask)
        r = S * 0.38
        d.ellipse((c - r, c - r, c + r, c + r), fill=255)
        ox, oy, r2 = c + S * 0.2, c - S * 0.17, S * 0.32  # «вырезаем» круг сверху справа — остаётся полумесяц
        d.ellipse((ox - r2, oy - r2, ox + r2, oy + r2), fill=0)
        img = Image.new("RGBA", (S, S), "#546e7a")
        img.putalpha(mask)
    return img.resize((size, size), Image.LANCZOS)


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        u = uuid.UUID(text)
        super().__init__(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]


class _PROPVARIANT(ctypes.Structure):  # только вариант VT_LPWSTR
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("pwszVal", ctypes.c_wchar_p), ("pad", ctypes.c_void_p)]


def _vcall(obj, index, argtypes, *args, restype=ctypes.HRESULT):
    """Вызов метода COM-интерфейса по номеру в таблице методов (HRESULT-ошибка → OSError)."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])(obj, *args)


def _query(obj, iid):
    out = ctypes.c_void_p()
    _vcall(obj, 0, [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(_GUID(iid)), ctypes.byref(out))
    return out


def _save_shortcut(lnk, target, args, workdir, icon, app_id):
    """Ярлык .lnk с AppUserModelID (IShellLinkW + IPropertyStore + IPersistFile)."""
    ole32 = ctypes.OleDLL("ole32")
    try:
        ole32.CoInitialize(None)
    except OSError:
        pass  # COM в этом потоке уже инициализирован в другом режиме — работать можно
    link = ctypes.c_void_p()
    ole32.CoCreateInstance(ctypes.byref(_GUID("00021401-0000-0000-C000-000000000046")), None, 1,  # CLSID_ShellLink
                           ctypes.byref(_GUID("000214F9-0000-0000-C000-000000000046")), ctypes.byref(link))  # IShellLinkW
    store = persist = None
    try:
        wstr = [ctypes.c_wchar_p]
        _vcall(link, 20, wstr, target)  # SetPath
        _vcall(link, 11, wstr, args)  # SetArguments
        _vcall(link, 9, wstr, workdir)  # SetWorkingDirectory
        _vcall(link, 17, [ctypes.c_wchar_p, ctypes.c_int], icon, 0)  # SetIconLocation
        store = _query(link, "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")  # IPropertyStore
        key = _PROPERTYKEY(_GUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5)  # PKEY_AppUserModel_ID
        value = _PROPVARIANT(vt=31, pwszVal=app_id)  # VT_LPWSTR
        _vcall(store, 6, [ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT)], ctypes.byref(key), ctypes.byref(value))
        _vcall(store, 7, [])  # Commit
        persist = _query(link, "0000010B-0000-0000-C000-000000000046")  # IPersistFile
        _vcall(persist, 6, [ctypes.c_wchar_p, ctypes.c_int], str(lnk), 1)  # Save
    finally:
        for obj in (persist, store, link):
            if obj:
                _vcall(obj, 2, [], restype=ctypes.c_ulong)  # Release


def register_app_id():
    """Windows берёт имя и значок уведомлений программы без установщика из ярлыка в меню «Пуск» с тем же
    AppUserModelID; без ярлыка в уведомлении виден сам ID. Ярлык обновляется при каждом запуске —
    так он остаётся верным, даже если папку с программой перенесли."""
    try:
        if getattr(sys, "frozen", False):  # значок вшит в сам DTEK.exe
            target, args, workdir, icon = sys.executable, "", str(Path(sys.executable).parent), sys.executable
        else:  # запуск из исходников: pythonw.exe "dtek_gui.pyw", значок — dtek.ico рядом
            script = Path(__file__).resolve()
            target, args, workdir = str(Path(sys.executable).with_name("pythonw.exe")), f'"{script}"', str(script.parent)
            icon = str(script.with_name("dtek.ico"))
        lnk = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"
        _save_shortcut(lnk, target, args, workdir, icon, APP_ID)
    except (OSError, KeyError):
        pass  # не критично: уведомления придут, только без названия и значка программы


class App:
    def __init__(self):
        self.events = queue.Queue()  # всё из других потоков идёт сюда, tkinter трогаем только в главном
        self.wake = threading.Event()
        self.paused = False
        self.data = None
        self.hint_shown = False
        self.offline_since = None
        self.settings = load_settings()
        self.settings_error = read_settings()[1]  # settings.json испорчен — работаем с настройками по умолчанию
        self.problem = None  # текст ошибки адреса — показывается вместо статуса, пока адрес не исправят
        self.fired = set()  # уже отправленные напоминания (время события, за сколько минут)

        # свой AppUserModelID — иначе pythonw.exe показывает в панели задач значок Python
        register_app_id()
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        # иначе при масштабе Windows 125–150 % окно растягивается картинкой и текст размыт
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        self.root = tk.Tk()
        self.k = self.root.winfo_fpixels("1i") / 96  # масштаб экрана: размеры в пикселях ниже умножаем на него
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):  # кнопки, галочки, поля ввода крупнее
            tkfont.nametofont(name).configure(size=11)
        theme = self.settings["theme"]
        self.last_role = "muted"  # смысл цвета подписи «Перевірено о…» — чтобы перекрасить её при смене темы
        self.set_palette(theme == "dark" or (theme == "auto" and windows_dark_mode()))
        img = tray_image(False)  # значок окна и панели задач — тот же, что в трее
        self.window_icons = [ImageTk.PhotoImage(img), ImageTk.PhotoImage(img.resize((16, 16), Image.LANCZOS))]
        self.root.iconphoto(True, *self.window_icons)
        self.root.geometry(f"{self.px(980)}x{self.px(570)}")
        self.root.minsize(self.px(860), self.px(500))
        self.root.protocol("WM_DELETE_WINDOW", lambda: self.events.put(("quit",)))  # крестик — выход
        self.root.bind("<Unmap>", self.on_unmap)  # свернули — уходим в трей

        m = self.px(24)  # отступ от левого и правого края окна
        top = tk.Frame(self.root)
        top.pack(fill="x", padx=m, pady=(self.px(12), 0))
        self.address = tk.Label(top, font=("Segoe UI", 14, "bold"), anchor="w")
        self.address.pack(side="left")
        # просто значок без фона: полумесяц — включить тёмную тему, солнце — светлую
        self.theme_img = ImageTk.PhotoImage(theme_toggle_image(self.dark, self.px(26)))
        self.theme_btn = tk.Label(top, image=self.theme_img, cursor="hand2", bd=0)
        self.theme_btn.bind("<Button-1>", lambda e: self.toggle_theme())
        self.theme_btn.pack(side="right", padx=(self.px(10), 0))
        self.notify_btn = tk.Button(top, text="Сповіщення", command=self.edit_notify)
        self.notify_btn.pack(side="right", padx=(6, 0))
        self.address_btn = tk.Button(top, text="Змінити адресу", command=self.edit_address)
        self.address_btn.pack(side="right")

        # общий статус по городу — над статусом адреса; виден, только когда сайт его сообщает
        self.attention = tk.Label(self.root, font=("Segoe UI", 13), fg=self.p["red"], justify="left", anchor="w")
        self.attention.bind("<Configure>", lambda e: self.attention.config(wraplength=e.width - 10))
        self.status = tk.Label(self.root, font=("Segoe UI", 20, "bold"), anchor="w", justify="left")
        self.status.bind("<Configure>", lambda e: self.status.config(wraplength=e.width - 10))  # длинные причины ЦЕК
        self.status.pack(fill="x", padx=m, pady=(self.px(10), 0))
        self.info = tk.Label(self.root, font=("Segoe UI", 11), fg=self.p["muted"], anchor="w")
        self.info.pack(fill="x", padx=m)
        self.canvas = tk.Canvas(self.root, height=self.px(160), bg=self.p["chart_bg"], highlightthickness=0)
        self.canvas.pack(fill="x", padx=m, pady=8)
        self.canvas.bind("<Configure>", lambda e: self.draw())

        bar = tk.Frame(self.root)
        bar.pack(fill="x", padx=m, pady=6)
        self.check_btn = tk.Button(bar, text="Перевірити зараз", command=self.wake.set)
        self.check_btn.pack(side="left")
        self.pause_btn = tk.Button(bar, text="Пауза", command=self.toggle_pause)
        self.pause_btn.pack(side="left", padx=6)
        self.last = tk.Label(bar, font=("Segoe UI", 11), fg=self.p["muted"])
        self.last.pack(side="right")

        tk.Label(self.root, text="Історія змін", font=("Segoe UI", 12, "bold"), anchor="w").pack(fill="x", padx=m)
        log_box = tk.Frame(self.root)
        log_box.pack(fill="both", expand=True, padx=m, pady=(0, self.px(16)))
        scroll = tk.Scrollbar(log_box, orient="vertical")

        def on_scroll(first, last):  # полоса прокрутки видна, только когда записи не помещаются в поле
            scroll.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                scroll.pack_forget()
            elif not scroll.winfo_ismapped():
                scroll.pack(side="right", fill="y", before=self.log)

        self.log = tk.Text(log_box, height=4, font=("Consolas", 11), state="disabled", wrap="word",
                           yscrollcommand=on_scroll)
        scroll.config(command=self.log.yview)
        self.log.pack(side="left", fill="both", expand=True)

        self.icon = pystray.Icon("dtek", tray_image(False), "ДТЕК", menu=pystray.Menu(
            # default + невидимый: срабатывает по ЛКМ, в меню ПКМ не показывается
            pystray.MenuItem("Відкрити", lambda: self.events.put(("show",)), default=True, visible=False),
            pystray.MenuItem("Пауза", lambda: self.events.put(("pause",)), checked=lambda item: self.paused),
            pystray.MenuItem("Закрити", lambda: self.events.put(("quit",))),
        ))
        self.icon.run_detached()
        if self.settings_error:
            text = (f"{self.settings_error}.\n\nПрограма працює з налаштуваннями за замовчуванням. Виправте файл "
                    f"і перезапустіть програму — або задайте адресу й сповіщення заново: перед збереженням "
                    f"зіпсований файл буде скопійовано в {BROKEN_SETTINGS_COPY.name}.")
            self.add_log(self.settings_error)
            self.root.after(300, lambda: messagebox.showwarning("Налаштування", text, parent=self.root))
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.wait_show_request, daemon=True).start()
        self.tick()
        self.pump()

    # --- фоновый поток: только сеть ---
    def worker(self):
        while True:
            delay = interval_sec(self.settings["interval_min"])
            address = self.settings["address"]
            if not address:
                delay = None  # ждём, пока пользователь введёт адрес
                self.events.put(("bad_address", "Файл налаштувань пошкоджено — вкажіть адресу заново"
                                 if self.settings_error else "Вкажіть адресу: кнопка «Змінити адресу»"))
            elif not self.paused:
                self.events.put(("checking",))
                try:
                    self.events.put(("data", fetch(address, self.settings["source"])))
                except FetchError as e:
                    if e.kind == "address":  # повтор не поможет — ждём новый адрес
                        delay = None
                        self.events.put(("bad_address", str(e)))
                    else:  # нет интернета/сайт недоступен — пробуем чаще, пока не получится
                        delay = RETRY_SEC
                        self.events.put(("error", str(e)))
                except Exception as e:
                    delay = RETRY_SEC
                    self.events.put(("error", str(e)))
            self.wake.wait(delay)
            self.wake.clear()

    # --- главный поток ---
    def pump(self):
        try:
            while True:
                ev = self.events.get_nowait()
                if ev[0] == "checking":
                    self.set_last("Перевіряю…", "blue")
                    self.check_btn.config(state="disabled")
                elif ev[0] == "data":
                    self.on_data(ev[1])
                    self.check_btn.config(state="normal")
                elif ev[0] == "error":
                    if self.offline_since is None:
                        self.offline_since = datetime.now()
                        self.add_log(f"Немає зв'язку з сервером: {ev[1][:100]}")
                    retry = datetime.now() + timedelta(seconds=RETRY_SEC)
                    self.set_last(f"Немає зв'язку з {self.offline_since:%H:%M} · повтор о {retry:%H:%M:%S}", "red")
                    self.check_btn.config(state="normal")
                elif ev[0] == "bad_address":
                    if self.problem != ev[1]:
                        self.add_log(ev[1])
                    self.problem = ev[1]
                    self.set_last("Адресу не знайдено", "red")
                    self.check_btn.config(state="normal")
                    self.render()
                elif ev[0] == "show":
                    self.show()
                elif ev[0] == "pause":
                    self.toggle_pause()
                elif ev[0] == "quit":
                    self.icon.stop()
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(250, self.pump)

    def tick(self):
        self.render()  # «сейчас свет есть/нет» меняется со временем, даже без новых данных
        self.remind()
        self.root.after(30_000, self.tick)

    def remind(self):
        # при экстренных отключениях или аварии по дому график не действует — напоминания по нему вводят в заблуждение
        if self.paused or not self.data or self.data["emergency"] or self.data["current"].get("outage"):
            return
        for t, kind, lead in due_reminders(self.data["days"], datetime.now(), self.settings["notify"], self.fired):
            self.fired.add((t, lead))
            text = f"Через {lead} хвилин {'увімкнуть' if kind == 'on' else 'вимкнуть'} світло (о {t:%H:%M})"
            self.add_log(text)
            self.notify(text, f"{self.src()}: " + ("скоро увімкнення" if kind == "on" else "скоро вимкнення"))

    def on_data(self, cur):
        if cur["query"] != self.settings["address"] or cur["source"] != self.settings["source"]:
            return  # ответ на запрос, отправленный до смены адреса или энергокомпании — устарел
        self.problem = None
        changes = []
        if self.offline_since is not None:
            self.add_log(f"Зв'язок відновлено (не було з {self.offline_since:%H:%M})")
            self.offline_since = None
        if self.data is None:
            self.add_log("Завантажено графік. " + "; ".join(f"{d}: без світла {hours_off(r)}" for d, r in cur["days"].items() if r))
        else:
            changes = diff(self.data, cur)
            for c in changes:
                self.add_log(c)
            general = changes
            if cur["emergency"] != self.data["emergency"]:
                general = [c for c in changes if not c.startswith(EMERGENCY_LINES)]
                if self.settings["notify"]["emergency"]:
                    if cur["emergency"]:
                        city = city_text(cur["city_notice"])
                        self.notify("Графік зараз не діє." + (f" {city}" if city else ""), f"{self.src()}: введено екстрені відключення")
                    else:
                        self.notify("Знову діє графік відключень.", f"{self.src()}: екстрені відключення скасовано")
            if general:
                self.notify("; ".join(general)[:250], f"{self.src()}: графік змінився")
        self.data = cur
        nxt = datetime.now() + timedelta(seconds=interval_sec(self.settings["interval_min"]))
        self.set_last(f"Перевірено о {datetime.now():%H:%M:%S} — "
                      f"{'є зміни' if changes else 'без змін'} · наступна о {nxt:%H:%M}", "green")
        self.render()

    def render(self):
        d = self.data
        queue = d["queue_name"] if d else None
        self.address.config(text=(d["address"] if d else self.settings["address"] or "Адресу не вказано")
                                 + (f" · {queue}" if queue else ""))
        self.root.title("ДТЕК — графік відключень" + (f", {queue}" if queue else ""))
        if self.problem:
            self.status.config(text=self.problem, fg=self.p["red"])
            self.set_attention("")
            self.draw()
            return
        if not d:
            self.status.config(text="Завантаження…", fg=self.p["muted"])
            self.set_attention("")
            self.draw()
            return
        text, state = current_status(d["days"], datetime.now())
        color = {"off": self.p["red"], "maybe": self.p["orange"]}.get(state, self.p["green"])
        if d["current"].get("outage"):  # сайт показывает отключение именно по этому дому
            text, color = outage_text(d["current"]), self.p["red"]
        elif d["emergency"]:
            text, color = "Екстрені відключення — графік зараз не діє", self.p["red"]
        self.status.config(text=text, fg=color)
        self.info.config(text=f"Графік {self.src()}: {d['updated']}"
                              + (f" · статус адреси: {d['info_updated']}" if d["info_updated"] else "")
                              + (" · ПАУЗА" if self.paused else ""))
        self.set_attention("\n".join(t for t in (city_text(d["city_notice"]), d.get("address_notice")) if t))
        self.icon.title = ("[пауза] " if self.paused else "") + text[:100]
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        if not self.data:
            return
        w, k = c.winfo_width(), self.k
        top, row_h, step = 30 * k, 38 * k, 48 * k  # верх первой полосы, высота полосы, шаг между днями
        left = 72 * k
        cell = (w - left - 10 * k) / 24
        for h in range(24):
            c.create_text(left + h * cell + cell / 2, 13 * k, text=f"{h:02d}", fill=self.p["fg"], font=("Segoe UI", 10))
        y = top
        days = list(self.data["days"].items())
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%d.%m.%Y")
        if tomorrow not in self.data["days"]:
            days.append((tomorrow, None))
        for day, row in days:
            c.create_text(5 * k, y + row_h / 2, text=day[:5], anchor="w", fill=self.p["fg"], font=("Segoe UI", 12, "bold"))
            if not row:
                # день опубліковано, але для вашої черги годин немає — «даних немає», а не «не опубліковано»
                note = "графік ще не опубліковано" if day not in self.data["days"] else "даних немає"
                c.create_text(left, y + row_h / 2, text=note, anchor="w", fill=self.p["empty"], font=("Segoe UI", 11))
            else:
                for s in range(48):
                    x = left + s * cell / 2
                    c.create_rectangle(x, y, x + cell / 2, y + row_h, fill=self.p[slot_state(row, s)], width=0)
                for h in range(25):
                    c.create_line(left + h * cell, y, left + h * cell, y + row_h, fill=self.p["grid"])
                c.create_rectangle(left, y, left + 24 * cell, y + row_h, outline=self.p["border"])
            y += step
        now = datetime.now()
        x = left + (now.hour + now.minute / 60) * cell
        # отметка текущего времени: красная линия с треугольником снизу и время сверху
        tip = top + row_h + 6 * k
        c.create_line(x, 20 * k, x, tip, fill=self.p["marker"], width=4 * k)
        c.create_polygon(x - 8 * k, tip, x + 8 * k, tip, x, tip - 10 * k, fill=self.p["marker"], outline="")
        c.create_rectangle(x - 27 * k, 1, x + 27 * k, 24 * k, fill=self.p["marker"], outline="white")
        c.create_text(x, 12 * k, text=f"{now:%H:%M}", fill="white", font=("Segoe UI", 10, "bold"))
        y += 2 * k
        for i, (state, label) in enumerate([("on", "світло є"), ("off", "світла немає"), ("maybe", "можливе вимкнення")]):
            x0 = left + i * 200 * k
            c.create_rectangle(x0, y, x0 + 18 * k, y + 18 * k, fill=self.p[state], outline=self.p["border"])
            c.create_text(x0 + 26 * k, y + 9 * k, text=label, anchor="w", fill=self.p["fg"], font=("Segoe UI", 11))

    def px(self, v):
        return round(v * self.k)

    def src(self):
        """Название выбранной энергокомпании для подписей и уведомлений."""
        return SOURCES[self.settings["source"]]

    # --- тема ---

    def set_palette(self, dark):
        """Палитра + цвета по умолчанию для новых виджетов (окна «Адреса», «Сповіщення») + полоса заголовка."""
        self.dark, self.p = dark, THEMES["dark" if dark else "light"]
        p = self.p
        self.root.option_clear()  # в светлой теме — системные цвета Windows
        if dark:
            for pattern, color in [("*Background", p["bg"]), ("*Foreground", p["fg"]),
                                   ("*activeBackground", p["active"]), ("*activeForeground", p["fg"]),
                                   ("*highlightBackground", p["bg"]), ("*disabledForeground", p["muted"]),
                                   ("*Button.Background", p["button"]), ("*Entry.Background", p["field"]),
                                   ("*Text.Background", p["field"]), ("*insertBackground", p["fg"]),
                                   ("*selectBackground", "#3d5a80"), ("*selectForeground", p["fg"]),
                                   ("*Checkbutton.selectColor", p["field"]), ("*Radiobutton.selectColor", p["field"])]:
                self.root.option_add(pattern, color)
        self.root.configure(bg=p["bg"])
        dark_title_bar(self.root, dark)

    def toggle_theme(self):
        dark = not self.dark
        new = {**self.settings, "theme": "dark" if dark else "light"}
        try:
            save_settings(new)
            self.settings_saved()
        except OSError:
            pass  # тема всё равно сменится, просто не запомнится до следующего запуска
        self.settings = new
        self.set_palette(dark)
        p = self.p
        stack = [self.root]
        while stack:  # перекрасить уже созданные виджеты
            w = stack.pop()
            stack.extend(w.winfo_children())
            cls = w.winfo_class()
            if cls in ("Frame", "Toplevel"):
                w.config(bg=p["bg"])
            elif cls == "Label":
                w.config(bg=p["bg"], fg=p["fg"])
            elif cls == "Button":
                w.config(bg=p["button"], fg=p["fg"], activebackground=p["active"], activeforeground=p["fg"])
            elif cls == "Text":
                w.config(bg=p["field"], fg=p["fg"], insertbackground=p["fg"])
        # подписи с особым цветом
        self.info.config(fg=p["muted"])
        self.attention.config(fg=p["red"])
        self.last.config(fg=p[self.last_role])
        self.canvas.config(bg=p["chart_bg"])
        self.theme_img = ImageTk.PhotoImage(theme_toggle_image(self.dark, self.px(26)))  # ссылку держим, иначе Tk потеряет картинку
        self.theme_btn.config(image=self.theme_img)
        self.render()  # статус и график

    def set_last(self, text, role):
        """Подпись справа от кнопок («Перевірено о…»); role — ключ цвета в палитре."""
        self.last_role = role
        self.last.config(text=text, fg=self.p[role])

    def settings_saved(self):
        """После успешного сохранения файл снова исправен; испорченную версию save_settings уже скопировал."""
        if self.settings_error:
            self.settings_error = None
            self.add_log(f"Налаштування збережено заново; зіпсований файл — {BROKEN_SETTINGS_COPY.name}")

    def notify(self, message, title):
        """Уведомление Windows с названием и значком программы (см. register_app_id).
        В отдельном потоке: там WinRT сам настраивает COM, не мешая окну. Если toast не вышел — «шарик» из трея."""
        def run():
            # в шапке уведомления уже стоит название программы — «ДТЕК: » в заголовке лишнее
            if not show_toast(title.removeprefix("ДТЕК: ") or title, message, APP_ID):
                self.icon.notify(message, title)
        threading.Thread(target=run, daemon=True).start()

    def set_attention(self, text):
        """Строка «По місту…» над статусом; без текста скрыта, чтобы не оставлять пустую строку."""
        self.attention.config(text=text)
        if text and not self.attention.winfo_ismapped():
            self.attention.pack(fill="x", padx=self.px(24), pady=(self.px(10), 0), before=self.status)
        elif not text:
            self.attention.pack_forget()

    def add_log(self, line):
        self.log.config(state="normal")
        self.log.insert("1.0", f"[{datetime.now():%d.%m %H:%M}] {line}\n")
        self.log.config(state="disabled")

    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.config(text="Продовжити" if self.paused else "Пауза")
        self.check_btn.config(state="disabled" if self.paused else "normal")
        if self.paused:
            self.set_last("Пауза — перевірки зупинено", "orange")
        self.icon.icon = tray_image(self.paused)
        self.icon.update_menu()
        self.add_log("Пауза" if self.paused else "Перевірки відновлено")
        if not self.paused:
            self.wake.set()
        self.render()

    def new_dialog(self, title):
        """Скрытое окно-диалог; показывает его show_near, когда содержимое построено."""
        dlg = tk.Toplevel(self.root)
        dlg.withdraw()  # иначе Windows успеет показать его в углу экрана
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        if self.dark:
            dark_title_bar(dlg)
        return dlg

    def show_near(self, dlg, button):
        """Показать диалог под кнопкой, правым краем к её правому краю, не вылезая за экран."""
        dlg.update_idletasks()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        x = button.winfo_rootx() + button.winfo_width() - w
        y = button.winfo_rooty() + button.winfo_height() + self.px(4)
        x = max(0, min(x, dlg.winfo_screenwidth() - w))
        y = max(0, min(y, dlg.winfo_screenheight() - h - self.px(48)))  # 48 — место под панель задач
        dlg.geometry(f"+{x}+{y}")
        dlg.deiconify()
        dlg.grab_set()

    def edit_address(self):
        dlg = self.new_dialog("Адреса")
        tk.Label(dlg, text="Адреса").grid(row=0, column=0, sticky="w", padx=10, pady=8)
        entry = tk.Entry(dlg, width=40)
        entry.insert(0, self.settings["address"])
        entry.grid(row=0, column=1, sticky="w", padx=10, pady=8)
        source = tk.StringVar(value=self.settings["source"])
        site_btn = tk.Button(dlg, text=f"Сайт {self.src()}", command=lambda: webbrowser.open(SITES[source.get()]))
        site_btn.grid(row=0, column=2, sticky="e", padx=10)
        row = tk.Frame(dlg)
        row.grid(row=1, column=0, columnspan=3, sticky="w", padx=10, pady=(0, 6))
        tk.Label(row, text="Енергокомпанія:").pack(side="left")
        for key, name in SOURCES.items():
            tk.Radiobutton(row, text=name, value=key, variable=source,
                           command=lambda: site_btn.config(text=f"Сайт {SOURCES[source.get()]}")).pack(side="left", padx=(8, 0))
        tk.Label(dlg, fg=self.p["muted"], justify="left", wraplength=self.px(560),
                 text="Місто, вулиця, будинок через кому, напр.: Дніпро, Калинова, 116. "
                      "«м.» і «вул.» можна не писати. Чергу програма визначить сама. "
                      "Енергокомпанію вказано в рахунку за світло; якщо адресу не знайдено — спробуйте іншу.").grid(
            row=2, column=0, columnspan=3, sticky="w", padx=10)

        def ok():
            address = entry.get().strip()  # прочитать до закрытия окна
            if address.count(",") < 2:
                messagebox.showerror("Адреса", "Вкажіть місто, вулицю й будинок через кому.", parent=dlg)
                return
            new = {**self.settings, "address": address, "source": source.get()}
            try:
                save_settings(new)
            except OSError as e:
                messagebox.showerror("Адреса", f"Не вдалося зберегти налаштування: {e}", parent=dlg)
                return
            self.settings_saved()
            dlg.destroy()
            if address != self.settings["address"] or new["source"] != self.settings["source"]:
                self.settings, self.data, self.problem, self.fired = new, None, None, set()
                self.add_log(f"Вибрано адресу: {address} ({SOURCES[new['source']]})")
                self.render()
                self.wake.set()

        bar = tk.Frame(dlg)
        bar.grid(row=3, column=0, columnspan=3, sticky="e", padx=10, pady=10)
        tk.Button(bar, text="Зберегти", width=12, command=ok).pack(side="left", padx=4)
        tk.Button(bar, text="Скасувати", width=12, command=dlg.destroy).pack(side="left")
        dlg.bind("<Return>", lambda e: ok())
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        self.show_near(dlg, self.address_btn)
        entry.focus_set()

    def edit_notify(self):
        dlg = self.new_dialog("Сповіщення")
        tk.Label(dlg, text="Нагадувати:", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        boxes = {}
        for key, label, _, _, _ in REMINDERS:
            boxes[key] = tk.BooleanVar(value=self.settings["notify"][key])
            tk.Checkbutton(dlg, text=label, variable=boxes[key]).pack(anchor="w", padx=12)
        tk.Label(dlg, text="Повідомляти:", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        for key, label, _ in EVENTS:
            boxes[key] = tk.BooleanVar(value=self.settings["notify"][key])
            tk.Checkbutton(dlg, text=label, variable=boxes[key]).pack(anchor="w", padx=12)

        def ok():
            new = {**self.settings, "notify": {k: v.get() for k, v in boxes.items()}}
            try:
                save_settings(new)
            except OSError as e:
                messagebox.showerror("Сповіщення", f"Не вдалося зберегти налаштування: {e}", parent=dlg)
                return
            self.settings_saved()
            self.settings = new
            dlg.destroy()

        bar = tk.Frame(dlg)
        bar.pack(anchor="e", padx=10, pady=10)
        tk.Button(bar, text="Зберегти", width=12, command=ok).pack(side="left", padx=4)
        tk.Button(bar, text="Скасувати", width=12, command=dlg.destroy).pack(side="left")
        dlg.bind("<Return>", lambda e: ok())
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        self.show_near(dlg, self.notify_btn)

    def on_unmap(self, event):
        if event.widget is self.root and self.root.state() == "iconic":
            self.hide()

    def hide(self):
        self.root.withdraw()
        if not self.hint_shown:
            self.hint_shown = True
            self.notify("ЛКМ по значку — відкрити, ПКМ — пауза/закрити.", "Програма працює в треї")

    def wait_show_request(self):  # повторный запуск программы — показать это окно
        ev = show_event()
        while K32.WaitForSingleObject(ev, 0xFFFFFFFF) == 0:
            self.events.put(("show",))

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()


def self_check():
    row = {"1": "no", "2": "first", "3": "second", "4": "maybe"}
    assert [slot_state(row, s) for s in range(8)] == ["off", "off", "off", "on", "on", "off", "maybe", "maybe"]
    assert current_status({"27.11.2026": row}, datetime(2026, 11, 27, 0, 10)) == ("Зараз: світла немає, до 01:30", "off")
    assert current_status({}, datetime(2026, 11, 27, 0, 10))[1] is None
    day = datetime(2026, 11, 27)
    days = {"27.11.2026": {"1": "no", "2": "first", "11": "no"}}  # нет света 00:00–01:30 и 10:00–11:00
    assert transitions(days, day) == [(day.replace(hour=1, minute=30), "on"), (day.replace(hour=10), "off"),
                                      (day.replace(hour=11), "on")]
    every = dict(DEFAULT_NOTIFY, on30=True)
    assert due_reminders(days, day.replace(hour=9, minute=30), DEFAULT_NOTIFY, set()) == [(day.replace(hour=10), "off", 30)]
    assert due_reminders(days, day.replace(hour=9, minute=45), DEFAULT_NOTIFY, set()) == [(day.replace(hour=10), "off", 15)]
    assert due_reminders(days, day.replace(hour=9, minute=33), DEFAULT_NOTIFY, set()) == []  # окно 2 мин прошло
    assert due_reminders(days, day.replace(hour=10, minute=30), DEFAULT_NOTIFY, set()) == []  # включение выкл. по умолчанию
    assert due_reminders(days, day.replace(hour=10, minute=30), every, set()) == [(day.replace(hour=11), "on", 30)]
    assert due_reminders(days, day.replace(hour=9, minute=30), DEFAULT_NOTIFY, {(day.replace(hour=10), 30)}) == []


K32 = ctypes.WinDLL("kernel32", use_last_error=True)
K32.CreateMutexW.restype = K32.CreateEventW.restype = ctypes.c_void_p
K32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
K32.SetEvent.argtypes = [ctypes.c_void_p]


def already_running():
    """Именованный мьютекс Windows: живёт, пока жив процесс, поэтому после сбоя не остаётся «замка»."""
    global _mutex  # держим хэндл до выхода из программы
    _mutex = K32.CreateMutexW(None, False, r"Local\dtek_schedule_gui")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def show_event():
    """Общее событие «покажи окно»: вторая копия его взводит, первая ждёт (автосброс)."""
    return K32.CreateEventW(None, False, False, r"Local\dtek_schedule_show")


if __name__ == "__main__":
    if already_running():
        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # иначе Windows не даст первой копии выйти на передний план
        K32.SetEvent(show_event())
        raise SystemExit
    self_check()
    App().root.mainloop()
