import json
import os
import threading
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree

import requests

import companies
import places

DATASET = "https://raw.githubusercontent.com/Feashliaa/job-board-aggregator/main/data"
PUBLISHED = {
    "greenhouse": ("greenhouse_companies.json", "https://boards.greenhouse.io/{}"),
    "lever": ("lever_companies.json", "https://jobs.lever.co/{}"),
    "ashby": ("ashby_companies.json", "https://jobs.ashbyhq.com/{}"),
    "join": ("join_company_ids.json", "https://join.com/companies/{}"),
}
START = Path(__file__).with_name("career_sites.json")
CRAWL = "https://index.commoncrawl.org"
CRAWLED = {
    "personio": ("*.jobs.personio.de", "*.jobs.personio.com"),
    "softgarden": ("*.softgarden.io",),
    "recruitee": ("*.recruitee.com",),
    "smartrecruiters": ("jobs.smartrecruiters.com/*",),
    "teamtailor": ("*.teamtailor.com",),
}
LIST_DAYS = 30
HERE_DAYS = 3
CHECK_DAYS = 14
GONE_DAYS = 60
WORKERS = 6
MAX_POINTS = 40
MARGIN_KM = 3
ANYWHERE = "*"
MAX_ERRORS = 20
SAVE_EVERY = 300
CRAWL_TRIES = 3
CRAWL_PAUSE = 5
CRAWL_ROUNDS = 8
ROUND_PAUSE = 60


def ask_crawl(address, params):
    for attempt in range(1, CRAWL_TRIES + 1):
        try:
            res = requests.get(address, params=params, headers={"User-Agent": "JobSearch/1.0"}, timeout=90)
            if res.ok and res.text.strip():
                return res
            error = f"HTTP {res.status_code}" if not res.ok else "empty answer"
        except requests.RequestException as exc:
            error = type(exc).__name__
        if attempt < CRAWL_TRIES:
            time.sleep(CRAWL_PAUSE * attempt)
    raise OSError(f"the Common Crawl index does not answer ({error})")


def published(system):
    file, address = PUBLISHED[system]
    res = requests.get(f"{DATASET}/{file}", timeout=60)
    res.raise_for_status()
    for name in res.json():
        yield address.format(quote(str(name["slug"] if isinstance(name, dict) else name), safe="%"))


def crawled(system, done):
    name = ask_crawl(f"{CRAWL}/collinfo.json", {}).json()[0]["id"]
    missing = 0
    for pattern in CRAWLED[system]:
        try:
            pages = ask_crawl(f"{CRAWL}/{name}-index", {"url": pattern, "output": "json", "showNumPages": "true"}).json()["pages"]
        except OSError:
            missing += 1
            continue
        for page in range(pages):
            mark = f"{name} {pattern} {page}"
            if mark in done:
                continue
            try:
                text = ask_crawl(f"{CRAWL}/{name}-index", {"url": pattern, "fl": "url", "page": page}).text
            except OSError:
                missing += 1
                continue
            yield from text.split()
            done.append(mark)
    if missing:
        raise OSError(f"the Common Crawl index left {missing} requests unanswered")


def reach_of(item, jobs, towns):
    if item["system"] == "smartrecruiters" and len(jobs) >= 100:
        return ANYWHERE
    spots = set()
    for job in jobs:
        points = companies.points_of(job, towns)
        if job["remote"] or not points:
            return ANYWHERE
        spots.update(f"{lat:.2f},{lon:.2f}" for lat, lon in points)
    return " ".join(sorted(spots)) if len(spots) <= MAX_POINTS else ANYWHERE


def look(item, towns):
    try:
        jobs = companies.FETCH[item["system"]](item, [], set())
    except (ValueError, ElementTree.ParseError):
        return ["", "", ""]
    except requests.RequestException as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status is None or status == 403 or status >= 500:
            raise
        return [None, "", ""]
    found = set().union(*(companies.countries_of(job, towns) for job in jobs))
    codes = " ".join(sorted(country for country in found if len(country) == 2))
    name = next((job["company"] for job in jobs if job["company"]), "") if item["system"] not in companies.TITLED else ""
    return [codes, name, reach_of(item, jobs, towns)]


class Directory:
    def __init__(self, path, registry, towns):
        self.path = path
        self.registry = registry
        self.towns = towns
        self.lock = threading.RLock()
        self.crawling = threading.Lock()
        self.pins = []
        self.running = False
        self.unsaved = 0
        self.data = self.read()

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        return {name: data.get(name) if isinstance(data.get(name), dict) else {} for name in ("lists", "boards")}

    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.path)
            self.unsaved = 0
        self.registry.save()

    def start(self, settings):
        if "companies" not in settings["sites"] or not settings["locations"]:
            return
        with self.lock:
            self.pins = settings["locations"]
            if self.running:
                return self.register()
            self.running = True
        threading.Thread(target=self.refresh, daemon=True).start()

    def refresh(self):
        today = date.today().isoformat()
        try:
            self.towns.load()
            self.register()
            checks = [threading.Thread(target=self.check, args=(system, today), daemon=True) for system in (*PUBLISHED, *CRAWLED)]
            for check in checks:
                check.start()
            for check in checks:
                check.join()
            self.save()
            state = self.status()
            print(f"[directory] {state['checked']} career sites checked, {state['near']} with jobs near your places or remote", flush=True)
        except Exception as exc:
            print(f"[directory] The company directory could not be updated: {exc}", flush=True)
        finally:
            self.running = False

    def here(self, codes):
        return bool(codes) and any(pin["country"] in codes.split() for pin in self.pins)

    def near(self, codes, reach):
        if not self.here(codes) or reach == ANYWHERE:
            return self.here(codes)
        points = [tuple(map(float, spot.split(","))) for spot in reach.split()]
        return any(places.distance((pin["lat"], pin["lon"]), point) <= pin["radius_km"] + MARGIN_KM for pin in self.pins for point in points)

    def register(self):
        with self.lock:
            bases = {key: base for known in self.data["lists"].values() for key, base in known["sites"].items()}
            boards = [(key, *board) for key, board in self.data["boards"].items() if key in bases]
        for key, when, codes, name, reach in boards:
            if self.near(codes, reach):
                self.add(companies.detect(bases[key]), when, codes, name)

    def add(self, item, when, codes, name):
        with self.registry.lock:
            key = self.registry.add(item, name, when, True)
            self.registry.data["companies"][key]["home"] = codes if len(codes) == 2 else None

    def update(self, system, today):
        with self.lock:
            known = self.data["lists"][system]
        if not companies.older(known["date"], LIST_DAYS, today):
            return True
        sites, done = dict(known["sites"]), list(known["done"]) if known["date"] is None else []
        error = None
        try:
            if system in PUBLISHED:
                self.gather(system, published(system), sites)
            else:
                with self.crawling:
                    self.gather(system, crawled(system, done), sites)
        except (OSError, ValueError, KeyError, IndexError) as exc:
            error = exc
        with self.lock:
            self.data["lists"][system] = {"date": None if error else today, "sites": sites, "done": done}
        if error:
            print(f"[directory] {companies.SYSTEMS[system]}: {len(sites)} companies so far, the list is not complete yet ({error})", flush=True)
        return error is None

    def start_list(self, system):
        sites = {}
        if START.exists():
            self.gather(system, json.loads(START.read_text(encoding="utf-8")).get(system, []), sites)
        return sites

    @staticmethod
    def gather(system, addresses, sites):
        for address in addresses:
            item = companies.detect(address)
            if item and item["system"] == system:
                sites.setdefault(companies.key_of(item), item["base"])

    def due(self, system, today):
        with self.lock:
            if system not in self.data["lists"]:
                self.data["lists"][system] = {"date": None, "sites": self.start_list(system), "done": []}
            boards = self.data["boards"]
            waiting = []
            for key, base in self.data["lists"][system]["sites"].items():
                when, codes, *_ = boards.get(key) or (None, "")
                if companies.older(when, GONE_DAYS if codes is None else HERE_DAYS if self.here(codes) else CHECK_DAYS, today):
                    waiting.append((when or "", key, base))
            return [companies.detect(base) for _, _, base in sorted(waiting)]

    def check(self, system, today):
        self.check_due(system, today)
        for _ in range(CRAWL_ROUNDS):
            complete = self.update(system, today)
            self.check_due(system, today)
            if complete:
                return
            time.sleep(ROUND_PAUSE)

    def check_due(self, system, today):
        boards, turn, errors = iter(self.due(system, today)), threading.Lock(), [0]

        def work():
            while errors[0] < MAX_ERRORS:
                with turn:
                    item = next(boards, None)
                if item is None:
                    return
                try:
                    found = look(item, self.towns)
                except Exception:
                    errors[0] += 1
                    continue
                errors[0] = 0
                self.note(item, today, *found)

        workers = [threading.Thread(target=work, daemon=True) for _ in range(WORKERS)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        if self.unsaved:
            self.save()
        if errors[0] >= MAX_ERRORS:
            print(f"[directory] {companies.SYSTEMS[system]} does not answer right now, the rest follows later.", flush=True)

    def note(self, item, today, codes, name, reach):
        if self.near(codes, reach):
            self.add(item, today, codes, name)
        with self.lock:
            self.data["boards"][companies.key_of(item)] = [today, codes, name, reach]
            self.unsaved += 1
            full = self.unsaved >= SAVE_EVERY
        if full:
            self.save()

    def status(self):
        with self.lock:
            known = {key for item in self.data["lists"].values() for key in item["sites"]}
            boards = [board for key, board in self.data["boards"].items() if key in known]
            return {
                "running": self.running,
                "known": len(known),
                "checked": len(boards),
                "here": sum(self.here(codes) for _, codes, *_ in boards),
                "near": sum(self.near(codes, reach) for _, codes, _, reach in boards),
            }
