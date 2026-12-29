"""Pure helpers: match a free-form address against the site's street list and turn
getHomeNum answers + fact schedule slots into plain data. No network here."""

import re

# Type prefixes the site uses ("м. Дніпро", "вул. Пчілки Олени") and their full-word forms.
_PREFIX_RE = re.compile(
    r"^(м|с|смт|сел|селище|місто|село|вул|вулиця|пров|провулок|просп|проспект|пр|бул|бульв|бульвар|"
    r"пл|площа|шосе|туп|тупик|узвіз|наб|набережна|майдан|мкр|ж/м|проїзд|лінія|алея|в'їзд|дорога|квартал|кв-л)\.?\s+"
)
_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'"})

EMERGENCY_MARK = "Екстренні відключення"


class AddressError(ValueError):
    pass


def _lower(s):
    return re.sub(r"\s+", " ", str(s).lower().translate(_APOSTROPHES)).strip()


def normalize(s):
    t = _lower(s)
    while True:  # strip stacked prefixes: "м. Дніпро" → "дніпро"
        stripped = _PREFIX_RE.sub("", t, count=1)
        if stripped == t:
            return t
        t = stripped


def parse_address(text):
    """'Дніпро, Пчілки Олени, 5' → (city, street, house). The street itself may contain commas."""
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    if len(parts) < 3:
        raise AddressError('Адреса має бути у форматі "Місто, Вулиця, Будинок", наприклад "Дніпро, Пчілки Олени, 5"')
    return parts[0], ", ".join(parts[1:-1]), parts[-1]


def pick_one(query, options, what):
    """Verbatim match, then normalized exact, then a unique substring; otherwise AddressError."""
    options = list(options)
    verbatim = [o for o in options if _lower(o) == _lower(query)]
    if len(verbatim) == 1:
        return verbatim[0]
    q = normalize(query)
    exact = [o for o in options if normalize(o) == q]
    if len(exact) == 1:
        return exact[0]
    candidates = exact or [o for o in options if q in normalize(o)]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise AddressError(f'{what} "{query}" не знайдено')
    raise AddressError(f'{what} "{query}" неоднозначна, варіанти: ' + "; ".join(candidates[:20]))


def _norm_house(h):
    return re.sub(r'[\s"«»]', "", str(h).upper().translate(_APOSTROPHES))


def pick_house(query, houses):
    houses = list(houses)
    q = _norm_house(query)
    for h in houses:
        if _norm_house(h) == q:
            return h
    lead = lambda s: (re.match(r"\d+", s) or [None])[0]  # leading house number, e.g. "71" of "71А"
    similar = [h for h in houses if lead(q) and lead(_norm_house(h)) == lead(q)]
    raise AddressError(f'Будинок "{query}" не знайдено на цій вулиці' + (f", схожі: {', '.join(similar)}" if similar else ""))


# Hour key "1".."24" (hour k = (k-1):00–k:00) → two half-hour states.
_HALVES = {
    "yes": ("on", "on"), "no": ("off", "off"), "first": ("off", "on"), "second": ("on", "off"),
    "maybe": ("maybe", "maybe"), "mfirst": ("maybe", "on"), "msecond": ("on", "maybe"),
}


def _hhmm(half):
    return f"{half // 2:02d}:{'30' if half % 2 else '00'}"


def summarize_day(slots):
    """{'1': 'yes', ...} → {'off': ['04:00-08:00', ...], 'maybe': [...], 'unknown': bool}."""
    states, unknown = [], False
    for k in range(1, 25):
        pair = _HALVES.get((slots or {}).get(str(k)))
        unknown |= pair is None
        states.extend(pair or ("unknown", "unknown"))
    ranges = {"off": [], "maybe": []}
    i = 0
    while i < 48:
        j = i
        while j < 48 and states[j] == states[i]:
            j += 1
        if states[i] in ranges:
            ranges[states[i]].append(f"{_hhmm(i)}-{'24:00' if j == 48 else _hhmm(j)}")
        i = j
    return {**ranges, "unknown": unknown}


def is_emergency(record):
    return EMERGENCY_MARK in str((record or {}).get("sub_type") or "")


def current_status(house):
    """One getHomeNum record → current state at the address."""
    outage = bool(house.get("sub_type") or house.get("start_date") or house.get("end_date"))
    reason = None
    if outage:
        reason = "планові ремонтні роботи" if str(house.get("type")) == "1" else (house.get("sub_type") or None)
    return {
        "outage": outage,
        "type": house.get("type") or None,
        "reason": reason,
        "start": house.get("start_date") or None,
        "estimated_end": house.get("end_date") or None,
        "emergency": is_emergency(house),
        "contact_osbb": bool(house.get("voluntarily")),  # site: ask your OSBB/ЖЕК for the schedule
    }


def city_notice(record):
    """City-wide record (key "-" of getHomeNum without a street) → notice or None."""
    if not record or not (record.get("sub_type") or record.get("start_date") or record.get("end_date")):
        return None
    return {
        "reason": record.get("sub_type") or None,
        "start": record.get("start_date") or None,
        "end": record.get("end_date") or None,
        "emergency": is_emergency(record),
    }
