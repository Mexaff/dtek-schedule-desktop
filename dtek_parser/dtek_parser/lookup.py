"""Open a DTEK shutdowns page in a real browser and look up one address.

The site is behind Incapsula, which rejects plain HTTP clients, so the page is loaded in
Edge (installed with Windows) or in the Chromium bundled in ./browser, and the same
getHomeNum request the site's own form sends is made from inside the page."""

import datetime
import os
from pathlib import Path

from .address import (city_notice, current_status, parse_address, pick_house, pick_one,
                      summarize_day)

DEFAULT_URL = "https://www.dtek-dnem.com.ua/ua/shutdowns"
BUNDLED_BROWSERS = Path(__file__).resolve().parent.parent / "browser"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
# Not needed for the data; skipping them makes the page load faster.
BLOCKED_TYPES = {"image", "font", "media"}
BLOCKED_HOSTS = ("hotjar.com", "google-analytics.com", "googletagmanager.com", "facebook.net",
                 "facebook.com", "doubleclick.net")

_READ_SITE_JS = """() => {
  if (typeof DisconSchedule === 'undefined') return null;
  const kyivDate = d => d.toLocaleDateString('sv-SE', { timeZone: 'Europe/Kyiv' });  // YYYY-MM-DD
  const fact = DisconSchedule.fact || {};
  const days = Object.keys(fact.data || {}).map(ts => ({ ts, date: kyivDate(new Date(Number(ts) * 1000)) }));
  return {
    streets: DisconSchedule.streets || {},
    factData: fact.data || {},
    factUpdate: fact.update || null,
    days,
    today: kyivDate(new Date()),
    names: (DisconSchedule.preset && DisconSchedule.preset.sch_names) || {},
    notice: (document.querySelector('.m-attention__text')?.innerText || '').replace(/\\n{2,}/g, '\\n').trim() || null,
  };
}"""

# street == '' asks for the city-wide record (answer.data["-"]).
_GET_HOME_NUM_JS = """({ city, street }) => new Promise((resolve, reject) => {
  // The site keeps street/house disabled until a city is picked; disabled fields are not serialized.
  $('#discon_form #street, #discon_form #house_num').prop('disabled', !street);
  $('#discon_form #city').val(city);
  $('#discon_form #street').val(street);
  $('#discon_form #house_num').val('');
  $.post(DisconSchedule.ajax.url, { method: 'getHomeNum', data: DisconSchedule.form.serializeArray() }, resolve, 'json')
    .fail(x => reject(new Error('getHomeNum: HTTP ' + x.status)));
})"""


class SiteError(RuntimeError):
    pass


def _launch(pw, browser):
    """browser: 'edge', 'chromium' or 'auto' (Edge, then bundled Chromium). Returns (browser, name)."""
    errors = []
    if browser in ("auto", "edge"):
        try:
            return pw.chromium.launch(channel="msedge", headless=True), "edge"
        except Exception as e:  # Edge missing or broken
            errors.append(f"edge: {e}")
    if browser in ("auto", "chromium"):
        try:
            return pw.chromium.launch(headless=True), "chromium"
        except Exception as e:
            errors.append(f"chromium: {e}")
    raise SiteError("Не вдалося запустити браузер. " + " | ".join(e.splitlines()[0] for e in errors))


def _block_extras(route):
    req = route.request
    if req.resource_type in BLOCKED_TYPES or any(h in req.url for h in BLOCKED_HOSTS):
        return route.abort()
    return route.continue_()


def _day(site, date, groups):
    ts = next((d["ts"] for d in site["days"] if d["date"] == date), None)
    if ts is None:
        return None  # the site has not published this day
    out = {"date": date, "groups": {}}
    for g in groups:
        slots = site["factData"].get(ts, {}).get(g)
        # slots: the site's raw hour values ("1".."24" → yes/no/first/second/maybe/...) for clients that draw their own chart
        out["groups"][g] = {"available": False} if not slots else {"available": True, **summarize_day(slots), "slots": slots}
    return out


def lookup(address_text, url=DEFAULT_URL, browser="auto"):
    city_q, street_q, house_q = parse_address(address_text)
    # Must be set before Playwright starts its driver; only the bundled Chromium is looked up there.
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BUNDLED_BROWSERS))
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        b, used = _launch(pw, browser)
        try:
            ctx = b.new_context(user_agent=USER_AGENT, locale="uk-UA", timezone_id="Europe/Kyiv")
            page = ctx.new_page()
            page.route("**/*", _block_extras)
            page.goto(url, wait_until="load", timeout=120_000)
            try:
                page.wait_for_function("() => window.$ && typeof DisconSchedule !== 'undefined' && DisconSchedule.ajax && DisconSchedule.ajax.url",
                                       timeout=60_000)
            except Exception:
                pass
            site = page.evaluate(_READ_SITE_JS)
            if not site:
                raise SiteError("На сторінці немає DisconSchedule: ймовірно, антибот віддав заглушку. Спробуйте ще раз.")

            city = pick_one(city_q, site["streets"].keys(), "Населений пункт")
            street = pick_one(street_q, site["streets"].get(city, []), "Вулиця")
            answer = page.evaluate(_GET_HOME_NUM_JS, {"city": city, "street": street})
            city_answer = page.evaluate(_GET_HOME_NUM_JS, {"city": city, "street": ""})
        finally:
            b.close()

    data = (answer or {}).get("data")
    if not isinstance(data, dict):
        raise SiteError(f"Неочікувана відповідь getHomeNum: {str(answer)[:300]}")
    house_key = pick_house(house_q, data.keys())
    house = data[house_key]
    groups = house.get("sub_type_reason") or []
    if isinstance(groups, str):
        groups = [groups]

    current = current_status(house)
    notice_city = city_notice(((city_answer or {}).get("data") or {}).get("-"))
    today = datetime.date.fromisoformat(site["today"])
    tomorrow = (today + datetime.timedelta(days=1)).isoformat()

    return {
        "address": f"{city}, {street}, {house_key}",
        "group": groups[0] if groups else None,
        "group_name": site["names"].get(groups[0], groups[0]) if groups else None,
        "groups": groups,
        "current": current,
        "emergency": current["emergency"] or bool(notice_city and notice_city["emergency"]),
        "schedule": {"today": _day(site, today.isoformat(), groups), "tomorrow": _day(site, tomorrow, groups)},
        "notice": site["notice"],
        "city_notice": notice_city,
        "info_updated": answer.get("updateTimestamp"),
        "schedule_updated": site["factUpdate"],
        "browser": used,
    }
