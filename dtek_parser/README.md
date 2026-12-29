# dtek_parser

Повертає у JSON для адреси (місто, вулиця, будинок) чергу, поточний стан, графік відключень на сьогодні й завтра, оголошення сайту та загальний статус по місту. Дані береться зі сторінки «Відключення» ДТЕК (за замовчуванням Дніпро: https://www.dtek-dnem.com.ua/ua/shutdowns).

## Встановлення
```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
# власний Chromium у папку browser\ (потрібен, якщо на машині немає Edge)
$env:PLAYWRIGHT_BROWSERS_PATH="$PWD\browser"; .\.venv\Scripts\python -m playwright install chromium-headless-shell
```

## Запуск
```powershell
.\.venv\Scripts\python -m dtek_parser "Дніпро, Пчілки Олени, 5"
.\.venv\Scripts\python -m dtek_parser "Дніпро, Пчілки Олени, 5" --browser chromium
.\.venv\Scripts\python -m dtek_parser "Київ, Хрещатик, 1" --url <сторінка shutdowns іншого ДТЕК>
```
`--browser`: `auto` (за замовчуванням: Edge, а якщо його немає — Chromium з `browser\`), `edge`, `chromium`.
Префікси «м.», «вул.» можна не писати. Код виходу: 0 — успіх, 1 — помилка (тоді в JSON є `error` і `error_kind`: `address` — виправте адресу, `site` — мережа/антибот, повторіть пізніше).

## Відповідь
| Поле | Зміст |
|---|---|
| `group`, `group_name`, `groups` | черга, напр. `GPV14.1` / «Черга 14.1» |
| `current` | стан за адресою зараз: `outage`, `reason`, `start`, `estimated_end`, `emergency`, `contact_osbb` (сайт радить звертатися до ОСББ/ЖЕК) |
| `emergency` | `true`, якщо екстрені відключення вказані для будинку або для міста — тоді графіки не діють |
| `schedule.today` / `schedule.tomorrow` | `null`, якщо ДТЕК ще не опублікував день; інакше `off` / `maybe` — інтервали `"HH:MM-HH:MM"` для кожної черги |
| `...groups.<черга>.slots` | сирі значення сайту по годинах (`"1"`..`"24"` → `yes`/`no`/`first`/`second`/`maybe`/`mfirst`/`msecond`) — для власних графіків |
| `notice` | текст вікна «Шановні клієнти!» або `null` |
| `city_notice` | загальний запис по місту з сайту (причина, початок, кінець) або `null` |
| `info_updated`, `schedule_updated` | коли сайт оновив статус адреси і графік |
| `browser`, `elapsed_s` | яким браузером і за скільки секунд отримано |

## Як це працює
Сайт захищений Incapsula, звичайні HTTP-запити отримують заглушку. Тому сторінка відкривається у справжньому браузері (без вікна), а запит `getHomeNum` надсилається зсередини сторінки — так само, як це робить форма пошуку на сайті. Картинки, шрифти й аналітика не завантажуються, щоб було швидше.

## Тести
```powershell
.\.venv\Scripts\python -m unittest discover tests
```
