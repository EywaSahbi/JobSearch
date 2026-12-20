import io
import json
import math
import os
import re
import sqlite3
import threading
import time
import zipfile

import requests

NOMINATIM = "https://nominatim.openstreetmap.org"
USER_AGENT = "JobSearch/1.0 (personal job search tool, run locally)"
TIMEOUT = 15
PAUSE = 1.0
MAX_FAILURES = 3

GEONAMES = "https://download.geonames.org/export/dump"
OTHER_NAMES_FROM = 15_000
FAR_TOWN_FROM = 20_000
SAME_NAME_SHARE = 0.1
OTHER_NAME = re.compile(r"[A-Za-zÀ-ɏ .'’/-]{4,}")
COUNTRY_NAMES = {
    "deutschland": "de", "österreich": "at", "schweiz": "ch", "usa": "us", "united states of america": "us",
    "uk": "gb", "great britain": "gb", "england": "gb", "scotland": "gb", "wales": "gb", "niederlande": "nl", "netherlands": "nl",
    "frankreich": "fr", "italien": "it", "spanien": "es", "polen": "pl", "belgien": "be", "czech republic": "cz",
    **dict.fromkeys((
        "deutschlandweit", "bundesweit", "norddeutschland", "süddeutschland", "ostdeutschland", "westdeutschland",
        "baden-württemberg", "bayern", "bavaria", "hessen", "mecklenburg-vorpommern", "niedersachsen", "lower saxony",
        "nordrhein-westfalen", "north rhine-westphalia", "nrw", "rheinland-pfalz", "saarland", "sachsen", "saxony",
        "sachsen-anhalt", "schleswig-holstein", "thüringen", "thuringia",
    ), "de"),
    **dict.fromkeys((
        "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida", "hawaii",
        "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts",
        "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
        "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
        "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont", "virginia", "washington", "west virginia",
        "wisconsin", "wyoming",
    ), "us"),
}
ALSO_REGIONS = {"georgia"}


class PlaceError(Exception):
    pass


def place(text):
    return re.sub(r"\s+", " ", re.sub(r"[\d()]+", " ", text or "")).strip()


def key(text):
    return place(text).lower()


def distance(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def point_of(item):
    try:
        return round(float(item["lat"]), 4), round(float(item["lon"]), 4)
    except (KeyError, TypeError, ValueError):
        return None


def parse(item):
    if not isinstance(item, dict):
        return None
    address = item.get("address") or {}
    name = (item.get("namedetails") or {}).get("name") or item.get("name") or ""
    country = str(address.get("country_code") or "").lower()
    point = point_of(item)
    if not name or not point or not re.fullmatch(r"[a-z]{2}", country):
        return None
    return {
        "name": name,
        "region": address.get("state") or address.get("region") or address.get("county") or "",
        "country": country,
        "country_name": address.get("country") or country.upper(),
        "lat": point[0],
        "lon": point[1],
    }


class Towns:
    def __init__(self, path, get=requests.get):
        self.path = path
        self.get = get
        self.lock = threading.Lock()
        self.db = None

    def load(self):
        with self.lock:
            if self.db is None:
                if not self.path.exists():
                    self.build()
                self.db = sqlite3.connect(self.path, check_same_thread=False)
        return self

    def download(self, name):
        res = self.get(f"{GEONAMES}/{name}", headers={"User-Agent": USER_AGENT}, timeout=60)
        res.raise_for_status()
        return res.content

    def build(self):
        packed = zipfile.ZipFile(io.BytesIO(self.download("cities1000.zip")))
        towns = {}
        for line in packed.read("cities1000.txt").decode("utf-8").splitlines():
            field = line.split("\t")
            country, people = field[8].lower(), int(field[14] or 0)
            names = {field[1], field[2]}
            if people >= OTHER_NAMES_FROM:
                names.update(name for name in field[3].split(",") if OTHER_NAME.fullmatch(name) and not name.isupper())
            for name in filter(None, map(key, names)):
                if people >= towns.get((name, country), (0, 0, -1))[2]:
                    towns[name, country] = (round(float(field[4]), 4), round(float(field[5]), 4), people)
        countries = {}
        for line in self.download("countryInfo.txt").decode("utf-8").splitlines():
            field = line.split("\t")
            if not line.startswith("#") and len(field) > 4 and key(field[4]) not in ALSO_REGIONS:
                countries[key(field[4])] = field[0].lower()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.unlink(missing_ok=True)
        db = sqlite3.connect(tmp)
        db.execute("create table towns (name text, country text, lat real, lon real, people integer, primary key (name, country)) without rowid")
        db.execute("create table countries (name text primary key, code text) without rowid")
        db.executemany("insert into towns values (?, ?, ?, ?, ?)", ((*where, *town) for where, town in towns.items()))
        db.executemany("insert into countries values (?, ?)", countries.items())
        db.commit()
        db.close()
        os.replace(tmp, self.path)

    def rows(self, query, name):
        with self.lock:
            return self.db.execute(query, (name,)).fetchall() if self.db and name else []

    def find(self, text):
        if len(key(text)) < 3:
            return []
        return self.rows("select country, lat, lon, people from towns where name = ? order by people desc", key(text))

    def country(self, text):
        if re.fullmatch(r"[A-Za-z]{2}", text or ""):
            return None
        found = self.rows("select code from countries where name = ?", key(text))
        return COUNTRY_NAMES.get(key(text)) or (found[0][0] if found else None)

    def countries(self, text, least=0):
        found = self.find(text)
        if not found or found[0][3] < least:
            return set()
        return {country for country, _, _, people in found if people >= found[0][3] * SAME_NAME_SHARE}


class Places:
    def __init__(self, path, get=requests.get, clock=time.monotonic, sleep=time.sleep, towns=None):
        self.path = path
        self.towns = towns or Towns(path.with_name("towns.db"))
        self.get = get
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.RLock()
        self.last = None
        self.blocked = False
        self.failures = 0
        self.cache = self.read()

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        cache = {}
        for country, entries in (data.items() if isinstance(data, dict) else []):
            for name, point in (entries.items() if isinstance(entries, dict) else []):
                usable = isinstance(point, list) and len(point) == 2 and all(isinstance(v, (int, float)) for v in point)
                if point is None or usable:
                    cache.setdefault(country, {})[name] = tuple(point) if point else None
        return cache

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def request(self, path, params):
        with self.lock:
            if self.last is not None:
                wait = self.last + PAUSE - self.clock()
                if wait > 0:
                    self.sleep(wait)
            try:
                res = self.get(
                    NOMINATIM + path,
                    params={**params, "format": "jsonv2"},
                    headers={"User-Agent": USER_AGENT},
                    timeout=TIMEOUT,
                )
            except requests.RequestException as exc:
                raise PlaceError(f"place lookup failed: {exc}") from exc
            finally:
                self.last = self.clock()
            if res.status_code in (403, 429):
                self.blocked = True
            if res.status_code != 200:
                raise PlaceError(f"place lookup failed with HTTP {res.status_code}")
            try:
                return res.json()
            except ValueError as exc:
                raise PlaceError("place lookup gave no readable answer") from exc

    def reset(self):
        with self.lock:
            self.blocked = False
            self.failures = 0

    def search(self, text):
        items = self.request("/search", {
            "q": text, "featureType": "settlement", "limit": 5,
            "addressdetails": 1, "namedetails": 1, "accept-language": "en",
        })
        found, seen = [], set()
        for result in map(parse, items if isinstance(items, list) else []):
            if result and (result["name"], result["region"], result["country"]) not in seen:
                seen.add((result["name"], result["region"], result["country"]))
                found.append(result)
        return found

    def nearest(self, lat, lon):
        item = self.request("/reverse", {
            "lat": lat, "lon": lon, "zoom": 10,
            "addressdetails": 1, "namedetails": 1, "accept-language": "en",
        })
        return None if not isinstance(item, dict) or "error" in item else parse(item)

    def known(self, country):
        return dict(self.cache.get(country, {}))

    @staticmethod
    def local_match(name, known):
        found = {n: p for n, p in known.items() if p}
        longer = [n for n in found if name.startswith((n + " ", n + "-"))]
        if longer:
            return found[max(longer, key=len)]
        shorter = [n for n in found if n.startswith(name + " ")]
        return found[shorter[0]] if len(shorter) == 1 else None

    def within(self, location):
        center = (location["lat"], location["lon"])

        def inside(text):
            verdict = None
            for part in re.split(r"[,/;]", text or ""):
                point = self.coordinates(part, location["country"])
                if point is None:
                    continue
                if distance(center, point) <= location["radius_km"]:
                    return True
                verdict = False
            return verdict

        return inside

    def coordinates(self, text, country):
        name = key(text)
        if not name:
            return None
        with self.lock:
            known = self.known(country)
            if name in known:
                return known[name]
            towns = self.towns.find(name)
            point = next(((lat, lon) for code, lat, lon, _ in towns if code == country), None)
            if point:
                self.cache.setdefault(country, {})[name] = point
                self.write()
                return point
            match = self.local_match(name, known)
            if match or self.blocked or (towns and towns[0][3] >= FAR_TOWN_FROM):
                return match
            try:
                items = self.request("/search", {"q": place(text), "countrycodes": country, "featureType": "settlement", "limit": 1})
            except PlaceError:
                self.failures += 1
                if self.failures >= MAX_FAILURES:
                    self.blocked = True
                return None
            self.failures = 0
            point = point_of(items[0]) if isinstance(items, list) and items else None
            self.cache.setdefault(country, {})[name] = point
            self.write()
            return point
