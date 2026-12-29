# ДТЕК — графік відключень (Windows)

Неофіційна програма: графік відключень світла за адресою, поточний стан і нагадування. Дані — з сайтів ДТЕК і ЦЕК
(Дніпропетровська область). Інструкція для користувача — [res/README.txt](dtek_schedule_v2/res/README.txt).

- `dtek_schedule_v2/` — програма (вікно `dtek_gui.pyw`, перевірка `dtek_monitor.py`, ЦЕК `cek.py`);
- `dtek_parser/` — отримання даних із сайту ДТЕК через браузер ([README](dtek_parser/README.md)). Папки мають лежати поруч.

## Запуск з коду
Спершу встановити `dtek_parser` (venv і Chromium — див. його README), потім:
```powershell
pip install pystray pillow winrt-runtime winrt-Windows.UI.Notifications winrt-Windows.Data.Xml.Dom
python dtek_schedule_v2\dtek_gui.pyw
```

## Збирання DTEK.exe
```powershell
powershell -ExecutionPolicy Bypass -File dtek_schedule_v2\build.ps1
```
Адреса й налаштування зберігаються у `settings.json` поруч із програмою; у репозиторій вони не потрапляють.
