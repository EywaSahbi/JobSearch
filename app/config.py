import copy
import json
import math
import os
import re

SOURCES = {
    "indeed": "Indeed",
    "linkedin": "LinkedIn",
    "glassdoor": "Glassdoor",
    "arbeitsagentur": "Arbeitsagentur",
    "stepstone": "StepStone",
    "absolventa": "Absolventa",
    "companies": "Company career sites",
}
MAX_LOCATIONS = 20
MAX_TERMS = 50
MAX_WORDS = 100
MAX_TEXT = 100
MAX_COMPANIES = 200
MAX_URL = 500
RADIUS_KM = (5, 200)
AGES = (24, 72, 168, 336, 720)
WEB_ADDRESS = re.compile(r"https?://[^\s/?#]+\.[^\s/?#]+(?:[/?#]\S*)?", re.IGNORECASE)

DEFAULTS = {
    "locations": [],
    "terms": [],
    "sites": list(SOURCES),
    "exclude_title": [],
    "keep_title": [],
    "companies": [],
    "hours": 168,
}
NOT_READY = "Set up your search first: open “Search settings”, add at least one place and one search term, and save."


def ready(settings):
    return bool(settings["locations"] and settings["terms"] and settings["sites"])


def one_line(value):
    return " ".join(value.split())[:MAX_TEXT] if isinstance(value, str) else ""


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def unique(values):
    seen, kept = set(), []
    for value in map(one_line, values if isinstance(values, list) else []):
        if value and value.lower() not in seen:
            seen.add(value.lower())
            kept.append(value)
    return kept


def clean_location(item, number, errors):
    if not isinstance(item, dict):
        errors.append(f"Location {number} is not valid.")
        return None
    name = one_line(item.get("name"))
    label = f"“{name}”" if name else f"Location {number}"
    place = {
        "name": name,
        "region": one_line(item.get("region")),
        "country": item.get("country") if isinstance(item.get("country"), str) else "",
        "country_name": one_line(item.get("country_name")),
        "lat": item.get("lat"),
        "lon": item.get("lon"),
        "radius_km": item.get("radius_km"),
    }
    before = len(errors)
    if not name:
        errors.append(f"{label}: the name is missing.")
    if not re.fullmatch(r"[a-z]{2}", place["country"]):
        errors.append(f"{label}: the country is not valid.")
    if not (is_number(place["lat"]) and -90 <= place["lat"] <= 90 and is_number(place["lon"]) and -180 <= place["lon"] <= 180):
        errors.append(f"{label}: the position on the map is not valid.")
    low, high = RADIUS_KM
    if not (is_number(place["radius_km"]) and low <= round(place["radius_km"]) <= high):
        errors.append(f"{label}: the radius must be between {low} and {high} km.")
    if len(errors) > before:
        return None
    place["radius_km"] = round(place["radius_km"])
    return place


def validate(data):
    if not isinstance(data, dict):
        return None, ["The settings are not valid."]
    errors = []

    items = data.get("locations") if isinstance(data.get("locations"), list) else []
    locations, seen = [], set()
    for number, item in enumerate(items, 1):
        place = clean_location(item, number, errors)
        if place is None:
            continue
        key = (place["name"].lower(), place["country"])
        if key in seen:
            errors.append(f"“{place['name']}” is on the map twice.")
        seen.add(key)
        locations.append(place)
    if not items:
        errors.append("Add at least one location.")
    elif len(items) > MAX_LOCATIONS:
        errors.append(f"Use at most {MAX_LOCATIONS} locations.")

    terms = unique(data.get("terms"))
    if not terms:
        errors.append("Add at least one search term.")
    elif len(terms) > MAX_TERMS:
        errors.append(f"Use at most {MAX_TERMS} search terms.")

    wanted = data.get("sites") if isinstance(data.get("sites"), list) else []
    unknown = [site for site in wanted if site not in SOURCES]
    sites = [site for site in SOURCES if site in wanted]
    if unknown:
        errors.append("Unknown source: " + ", ".join(map(str, unknown)) + ".")
    elif not sites:
        errors.append("Choose at least one source.")

    filters = {}
    for key in ("exclude_title", "keep_title"):
        words = unique(data.get(key))
        if len(words) > MAX_WORDS:
            errors.append(f"Use at most {MAX_WORDS} words per title filter.")
        bad = [word for word in words if not re.search(r"\w", word.strip("*"))]
        if bad:
            errors.append("Title filter words need a letter or digit: " + ", ".join(bad))
        filters[key] = words

    companies, bad, seen = [], [], set()
    for value in data.get("companies") if isinstance(data.get("companies"), list) else []:
        url = value.strip() if isinstance(value, str) else ""
        if not url:
            continue
        if len(url) > MAX_URL or not WEB_ADDRESS.fullmatch(url):
            bad.append(url[:60])
        elif url.lower() not in seen:
            seen.add(url.lower())
            companies.append(url)
    if bad:
        errors.append("Company career pages need full web addresses starting with https://: " + ", ".join(bad))
    if len(companies) > MAX_COMPANIES:
        errors.append(f"Use at most {MAX_COMPANIES} company career pages.")

    hours = data.get("hours", DEFAULTS["hours"])
    if hours not in AGES or isinstance(hours, bool):
        errors.append("Choose a posting age from the list.")

    if errors:
        return None, errors
    return {"locations": locations, "terms": terms, "sites": sites, **filters, "companies": companies, "hours": hours}, []


def load(path):
    if not path.exists():
        return copy.deepcopy(DEFAULTS)
    try:
        settings, errors = validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        settings, errors = None, [str(exc)]
    if settings is None:
        print(f"{path.name} could not be used ({errors[0]}), so no search is set up until you save new settings.", flush=True)
        return copy.deepcopy(DEFAULTS)
    return settings


def save(path, settings):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
