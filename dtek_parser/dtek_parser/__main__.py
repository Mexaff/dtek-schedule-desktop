"""python -m dtek_parser "Дніпро, Пчілки Олени, 5" [--url URL] [--browser auto|edge|chromium]"""

import argparse
import json
import sys
import time

from .address import AddressError
from .lookup import DEFAULT_URL, SiteError, lookup


def main(argv=None):
    p = argparse.ArgumentParser(prog="dtek_parser", description="Черга, поточний стан і графік відключень за адресою (JSON).")
    p.add_argument("address", help='"Місто, Вулиця, Будинок", напр. "Дніпро, Пчілки Олени, 5"')
    p.add_argument("--url", default=DEFAULT_URL, help="сторінка shutdowns потрібного ДТЕК (за замовчуванням Дніпро)")
    p.add_argument("--browser", choices=["auto", "edge", "chromium"], default="auto",
                   help="auto: Edge, якщо він є, інакше Chromium з папки browser")
    args = p.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8")  # Windows console defaults to cp1251/cp866
    started = time.monotonic()
    try:
        result = lookup(args.address, url=args.url, browser=args.browser)
        code = 0
    # error_kind: "address" — fix the address, retrying won't help; "site" — network/anti-bot, retry later.
    except AddressError as e:
        result, code = {"error": str(e), "error_kind": "address"}, 1
    except SiteError as e:
        result, code = {"error": str(e), "error_kind": "site"}, 1
    except Exception as e:  # network/timeouts from Playwright
        result, code = {"error": f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}", "error_kind": "site"}, 1
    result["elapsed_s"] = round(time.monotonic() - started, 1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
