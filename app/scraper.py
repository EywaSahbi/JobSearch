import argparse
import hashlib
import json
import re
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jobspy import scrape_jobs
from jobspy.glassdoor.constant import domains as GLASSDOOR_DOMAINS
from jobspy.indeed import Indeed
from jobspy.indeed.constant import countries as INDEED_COUNTRIES, country_codes as INDEED_CODES
from jobspy.linkedin import LinkedIn
from jobspy.model import Country, country_aliases

import apply
import apply_rules
import career_ops
import companies
import config
import directory
import places
import sources

RESULTS_PER_SEARCH = 30
MAX_DETAILS = 200

PORT = 8765
LOCAL_MODEL = "qwen3.5:9b"
LOCAL_CONTEXT = 65536

ROOT = Path(__file__).parent
OUTPUT_DIR = ROOT / "output"
DB_FILE = OUTPUT_DIR / "jobs.json"
JS_FILE = OUTPUT_DIR / "jobs.js"
VIEWER = ROOT / "viewer.html"
SETTINGS_FILE = ROOT / "settings.json"
CAREER_OPS_DIR = ROOT / "career-ops"
PLACES = places.Places(OUTPUT_DIR / "places.json")
COMPANIES = companies.Registry(OUTPUT_DIR / "companies.json")
DIRECTORY = directory.Directory(OUTPUT_DIR / "directory.json", COMPANIES, PLACES.towns)

JOBSPY_COUNTRIES = {code.lower(): country for country, code in INDEED_CODES.items()}
COUNTRIES = {
    "indeed": set(JOBSPY_COUNTRIES),
    "glassdoor": {code for code, country in JOBSPY_COUNTRIES.items() if country in GLASSDOOR_DOMAINS},
    **sources.COUNTRIES,
}

CITY_STATES = {"singapore", "hong kong", "luxembourg"}
NO_CITY = {"north rhine-westphalia", "nordrhein-westfalen", "nw", "germany", "deutschland", "de", "worldwide"} | ({
    str(getattr(name, "value", name)).lower() for name in (*Country, *INDEED_COUNTRIES.values(), *country_aliases)
} - CITY_STATES)
INTERVALS = {"yearly": "year", "monthly": "month", "weekly": "week", "daily": "day", "hourly": "hour"}
AGO = re.compile(r"(\d+)\s*(minute|minuten|min|hour|stunde|std)", re.IGNORECASE)
POSTED = {}


def linkedin_posted(card, *_):
    tag = card.find("time")
    found = AGO.search(tag.get_text(" ", strip=True)) if tag else None
    if not found:
        return None
    unit = "hours" if found.group(2).lower().startswith(("hour", "stunde", "std")) else "minutes"
    return sources.utc_text(datetime.now(timezone.utc) - timedelta(**{unit: int(found.group(1))})), True


def indeed_posted(raw, *_):
    return sources.stamp(raw.get("dateOnIndeed")), False


def remember_posted(cls, read):
    original = getattr(cls, "_process_job", None)
    if original is None:
        print(f"{cls.__name__}: JobSpy changed, posting times fall back to dates", flush=True)
        return

    def process(self, *args):
        post = original(self, *args)
        try:
            found = read(*args)
        except Exception:
            found = None
        if found and found[0]:
            POSTED[post.job_url] = found
        return post

    cls._process_job = process


remember_posted(Indeed, indeed_posted)
remember_posted(LinkedIn, linkedin_posted)


def title_pattern(words):
    parts = []
    for word in words:
        core = re.escape(word.strip("*"))
        parts.append(("" if word.startswith("*") else r"\b") + core + ("" if word.endswith("*") else r"\b"))
    return re.compile("|".join(parts) or r"(?!)", re.IGNORECASE)


def title_rules(settings):
    return title_pattern(settings["exclude_title"]), title_pattern(settings["keep_title"])


def excluded(title, rules):
    exclude, keep = rules
    title = title or ""
    return bool(exclude.search(title)) and not keep.search(title)


def city_of(location):
    first = (location or "").split(",")[0].strip()
    return "" if first.lower() in NO_CITY else first


def normalize(text):
    text = (text or "").lower()
    return re.sub(r"[^a-z0-9äöüß]+", " ", text).strip() or re.sub(r"[\W_]+", " ", text).strip()


def job_id(title, company, city):
    return hashlib.md5("|".join(map(normalize, (title, company, city))).encode("utf-8")).hexdigest()[:12]


def salary_of(row):
    amounts = sorted({int(a) for a in (row.get("min_amount"), row.get("max_amount")) if a})
    if not amounts:
        return None
    text = " – ".join(f"{a:,}" for a in amounts)
    text += f" {row.get('currency') or 'EUR'}"
    interval = INTERVALS.get(row.get("interval"))
    return f"{text} / {interval}" if interval else text


def to_record(row, term, now):
    city = city_of(row.get("location"))
    return {
        "id": job_id(row.get("title"), row.get("company"), city),
        "title": row.get("title") or "(untitled)",
        "company": row.get("company") or "",
        "city": city,
        "location": row.get("location") or "",
        "date_posted": str(row["date_posted"]) if row.get("date_posted") else None,
        "posted_at": row.get("posted_at"),
        "posted_approx": bool(row.get("posted_at") and row.get("posted_approx")),
        "job_type": row.get("job_type"),
        "job_level": row.get("job_level"),
        "is_remote": bool(row.get("is_remote")),
        "salary": salary_of(row),
        "description": row.get("description"),
        "apply_url": row.get("job_url_direct") or None,
        "links": {row["site"]: row["job_url"]},
        "portal": row.get("portal"),
        "terms": [term],
        "first_seen": now,
        "last_seen": now,
    }


def keep_posted(job, other):
    found = [one for one in (job, other) if one.get("posted_at")]
    if found:
        best = min(found, key=lambda one: (bool(one.get("posted_approx")), one["posted_at"]))
        job["posted_at"], job["posted_approx"] = best["posted_at"], bool(best.get("posted_approx"))


def carry(rec, old):
    if old:
        rec["first_seen"] = old["first_seen"]
        rec["apply_url"] = rec.get("apply_url") or old.get("apply_url")
        keep_posted(rec, old)
        for field in ("description", "salary", "job_type", "job_level", "date_posted"):
            if not rec.get(field) and old.get(field):
                rec[field] = old[field]
        if not rec.get("description") and old.get("detail_tries"):
            rec["detail_tries"] = old["detail_tries"]
    return rec


def retain(db, old, failed, keep_ids, now, lost_prefixes=()):
    kept = 0
    for job_id, job in old.items():
        lost = {
            site: url for site, url in job["links"].items()
            if site in failed or (site == "companies" and url.startswith(tuple(lost_prefixes)))
        }
        if job_id in db:
            for site, url in lost.items():
                db[job_id]["links"].setdefault(site, url)
                if site == "companies":
                    db[job_id]["portal"] = db[job_id].get("portal") or job.get("portal")
        elif lost:
            db[job_id] = {**job, "last_seen": now}
            kept += 1
        elif job_id in keep_ids:
            db[job_id] = job
            kept += 1
    return kept


def merge(db, rec):
    old = db.get(rec["id"])
    if old is None:
        db[rec["id"]] = rec
        return True
    old["links"].update(rec["links"])
    old["terms"] = sorted(set(old["terms"]) | set(rec["terms"]))
    old["is_remote"] = old["is_remote"] or rec["is_remote"]
    old["apply_url"] = old.get("apply_url") or rec.get("apply_url")
    old["portal"] = old.get("portal") or rec.get("portal")
    keep_posted(old, rec)
    for field in ("description", "salary", "job_type", "job_level", "date_posted"):
        if not old.get(field) and rec.get(field):
            old[field] = rec[field]
    return False


def covers(site, country):
    allowed = COUNTRIES.get(site)
    return allowed is None or country in allowed


def plan(settings, sites):
    groups = []
    for term in settings["terms"]:
        for location in settings["locations"]:
            here = [site for site in sites if site != "companies" and covers(site, location["country"])]
            if here:
                groups.append((term, location, here))
    return groups


def search(site, term, location, hours_old, inside=None):
    if site in sources.SEARCH:
        return sources.SEARCH[site](term, location, hours_old, RESULTS_PER_SEARCH, inside)
    country = JOBSPY_COUNTRIES.get(location["country"])
    named = site == "linkedin" and location.get("country_name")
    POSTED.clear()
    df = scrape_jobs(
        site_name=[site],
        search_term=term,
        location=f"{location['name']}, {location['country_name']}" if named else location["name"],
        distance=round(location["radius_km"] / 1.609),
        results_wanted=RESULTS_PER_SEARCH,
        hours_old=hours_old,
        country_indeed=country,
        fetch_description=(site == "glassdoor"),
        description_format="markdown",
        verbose=0,
    )
    error = df.attrs.get("errors", {}).get(site)
    if error:
        raise RuntimeError(error)
    rows = df.astype(object).where(df.notna(), None).to_dict("records")
    for row in rows:
        row["posted_at"], row["posted_approx"] = POSTED.get(row.get("job_url"), (None, False))
    return rows


def no_progress(phase, done, total, text):
    pass


def add_rows(db, old, rows, now, rules):
    new = dropped = 0
    for row, term in rows:
        if excluded(row.get("title"), rules):
            dropped += 1
            continue
        rec = to_record(row, term, now)
        if rec["id"] not in db:
            carry(rec, old.get(rec["id"]))
            new += rec["id"] not in old
        merge(db, rec)
    return new, dropped


def scrape_companies(db, old, settings, now, rules, progress, places, registry, reader, start, total):
    weight = total - start

    def step(done, count, name):
        progress("search", start + weight * done // max(count, 1), total, f"Company sites: {done} of {count} ({name})")

    rows, failed, count = registry.collect(reader, settings, places, now[:10], NO_CITY, step)
    new, dropped = add_rows(db, old, rows, now, rules)
    note = f", {len(failed)} could not be read" if failed else ""
    print(f"[companies] {count} company career sites: {len(rows) - dropped} matching jobs{note}", flush=True)
    return new, dropped, failed, count


def scrape(old, settings, sites, hours_old, now, progress=no_progress, places=PLACES, registry=COMPANIES):
    rules = title_rules(settings)
    groups = plan(settings, sites)
    searches = sum(len(here) for _, _, here in groups)
    with_companies = "companies" in sites
    total = searches + (max(3, searches // 3) if with_companies else 0)
    db, failed, lost_prefixes = {}, set(), []
    new = dropped = done = 0
    registry.start()
    reader = registry.read_ahead(settings, now[:10]) if with_companies else None
    for term, location, here in groups:
        inside = places.within(location)
        counts = []
        for site in here:
            progress("search", done, total, f"Searching: {term} · {location['name']} ({site})")
            done += 1
            try:
                rows = search(site, term, location, hours_old, inside)
            except Exception as exc:
                failed.add(site)
                counts.append(f"{site}: error ({str(exc)[:60]})")
                continue
            registry.learn_rows(rows, now[:10])
            wanted = [row for row in rows if not excluded(row.get("title"), rules)]
            dropped += len(rows) - len(wanted)
            for row in wanted:
                rec = to_record(row, term, now)
                if rec["id"] not in db:
                    carry(rec, old.get(rec["id"]))
                    new += rec["id"] not in old
                merge(db, rec)
            counts.append(f"{site} {len(wanted)}")
        print(f"[{done:>2}/{searches}] {term} · {location['name']}: {', '.join(counts)}", flush=True)
    if with_companies:
        found, skipped, broken, count = scrape_companies(db, old, settings, now, rules, progress, places, registry, reader, done, total)
        new, dropped = new + found, dropped + skipped
        if count and len(broken) == count:
            failed.add("companies")
        lost_prefixes = [item["base"] for item in broken]
    registry.save()
    print(f"{dropped} results dropped by the title filter")
    return db, new, failed, lost_prefixes


def linkedin_loader():
    try:
        from jobspy.linkedin import LinkedIn
        from jobspy.linkedin.constant import headers
        from jobspy.model import ScraperInput, Site
        from jobspy.util import RequestsRotating, create_session
        scraper = LinkedIn()
        scraper.scraper_input = ScraperInput(site_name=[Site.LINKEDIN])
        scraper.session = create_session(RequestsRotating(clear_cookies=True), scraper.scraper_input, headers)
    except Exception as exc:
        print(f"Skipping LinkedIn descriptions: {exc}")
        return None

    def load(url):
        match = re.search(r"(\d+)/?$", url)
        details = scraper._fetch_details(match.group(1)) if match else {}
        kinds = details.get("job_type")
        return {
            "description": details.get("description"),
            "job_level": details.get("job_level"),
            "job_type": kinds[0].value if kinds else None,
        }

    return load


def detail_loaders():
    loaders = dict(sources.DETAILS)
    linkedin = linkedin_loader()
    if linkedin:
        loaders["linkedin"] = linkedin
    loaders["companies"] = companies.details
    return loaders


def fetch_details(db, loaders, limit, progress=no_progress, pause=0.4):
    todo, counts = [], {}
    for job in db.values():
        if job.get("description") or job.get("detail_tries", 0) >= 2:
            continue
        site = next((name for name in loaders if name in job["links"]), None)
        if site and counts.get(site, 0) < limit:
            counts[site] = counts.get(site, 0) + 1
            todo.append((site, job))
    if not todo:
        return

    print(f"Loading {len(todo)} descriptions ...", flush=True)
    loaded, streaks, blocked = 0, {}, set()
    for i, (site, job) in enumerate(todo, 1):
        progress("details", i - 1, len(todo), f"Descriptions: {i} of {len(todo)}")
        if site in blocked:
            continue
        try:
            fields = loaders[site](job["links"][site]) or {}
        except Exception:
            fields = {}
        job["detail_tries"] = job.get("detail_tries", 0) + 1
        if fields.get("description"):
            loaded += 1
            streaks[site] = []
            for key in ("description", "job_level", "job_type", "date_posted"):
                if fields.get(key) and not job.get(key):
                    job[key] = fields[key]
            keep_posted(job, fields)
        else:
            streak = streaks.setdefault(site, [])
            streak.append(job)
            if len(streak) >= 5:
                for skipped in streak:
                    skipped["detail_tries"] -= 1
                blocked.add(site)
                print(f"  {site} is blocking right now, the rest follows on the next run.")
        if i % 25 == 0:
            print(f"  {i}/{len(todo)}", flush=True)
        time.sleep(pause)
    print(f"  {loaded} descriptions loaded")


def read_db(rules):
    if not DB_FILE.exists():
        return {}, None
    data = json.loads(DB_FILE.read_text(encoding="utf-8"))
    db = {j["id"]: j for j in data["jobs"] if not excluded(j["title"], rules)}
    return db, data.get("generated")


def save(db, generated, settings):
    data = {
        "generated": generated,
        "terms": settings["terms"],
        "locations": [{"name": place["name"], "radius_km": place["radius_km"]} for place in settings["locations"]],
        "jobs": list(db.values()),
    }
    text = json.dumps(data, ensure_ascii=False)
    OUTPUT_DIR.mkdir(exist_ok=True)
    DB_FILE.write_text(text, encoding="utf-8")
    JS_FILE.write_text("window.JOBS_DATA = " + text.replace("</", "<\\/") + ";\n", encoding="utf-8")


def sent_to_career_ops():
    return career_ops.sent_ids(CAREER_OPS_DIR) if career_ops.is_ready(CAREER_OPS_DIR) else set()


def run_scrape(settings, sites, hours_old, fast, progress=no_progress):
    if not config.ready(settings):
        raise ValueError(config.NOT_READY)
    now = datetime.now().isoformat(timespec="seconds")
    old, _ = read_db(title_rules(settings))
    PLACES.reset()
    try:
        PLACES.towns.load()
    except Exception as exc:
        print(f"The list of towns could not be loaded, so every town is looked up online: {exc}", flush=True)
    DIRECTORY.start({**settings, "sites": sites})
    db, new, failed, lost_prefixes = scrape(old, settings, sites, hours_old, now, progress)
    kept = retain(db, old, failed, sent_to_career_ops(), now, lost_prefixes)
    save(db, now, settings)
    if not fast:
        fetch_details(db, detail_loaders(), MAX_DETAILS, progress)
        save(db, now, settings)
    print(f"{new} new jobs, {len(db)} in total in {DB_FILE}, {len(old) + new - len(db)} old jobs removed, {kept} kept", flush=True)
    return new, len(db)


STATE = {"running": False, "percent": 0, "text": "", "new": None, "total": None, "error": None}
STATE_LOCK = threading.Lock()


def start_scrape(args):
    with STATE_LOCK:
        if STATE["running"]:
            return
        STATE.update(running=True, percent=0, text="Starting …", new=None, total=None, error=None)
    settings = config.load(SETTINGS_FILE)
    sites = args.sites or settings["sites"]

    def progress(phase, done, total, text):
        share = done / total if total else 1
        percent = share * 100 if args.fast else share * 50 + (50 if phase == "details" else 0)
        STATE.update(percent=round(percent, 1), text=text)

    def work():
        try:
            new, total = run_scrape(settings, sites, args.hours or settings["hours"], args.fast, progress)
            STATE.update(new=new, total=total, percent=100, text="Done")
        except Exception as exc:
            print(f"Scraping failed: {exc!r}", flush=True)
            STATE.update(error=str(exc) or type(exc).__name__)
        finally:
            STATE["running"] = False

    threading.Thread(target=work, daemon=True).start()


EVAL = {"running": False, "paused": False, "current": None, "started": 0.0, "queue": [], "failed": {}}
EVAL_LOCK = threading.Lock()
APPLY = {"session": None}
APPLY_LOCK = threading.Lock()


def applying():
    session = APPLY["session"]
    return bool(session) and session.public()["state"] in apply.BUSY


def apply_state(root, **extra):
    session = APPLY["session"]
    state = session.public() if session else None
    busy = state and state["state"] in apply.ACTIVE
    return {"session": state, "problems": [] if busy else apply.problems(root, LOCAL_MODEL), **extra}


def career_log(text):
    print(f"[career-ops] {text}", flush=True)


def queue_evaluation(root, ids):
    with EVAL_LOCK:
        for job_id in ids:
            EVAL["failed"].pop(job_id, None)
            if job_id != EVAL["current"] and job_id not in EVAL["queue"]:
                EVAL["queue"].append(job_id)
        if EVAL["running"] or not EVAL["queue"]:
            return
        EVAL["running"] = True
    threading.Thread(target=evaluate_queue, args=(root,), daemon=True).start()


def evaluate_queue(root):
    while True:
        while applying():
            EVAL["paused"] = True
            time.sleep(2)
        EVAL["paused"] = False
        with EVAL_LOCK:
            if not EVAL["queue"]:
                EVAL.update(running=False, current=None)
                return
            job_id = EVAL["queue"].pop(0)
            EVAL.update(current=job_id, started=time.time())
        try:
            line = career_ops.waiting(root).get(job_id)
            if line is None:
                continue
            career_log(f"evaluating {career_ops.label(line)} with {LOCAL_MODEL}")
            result = career_ops.evaluate_line(root, line, LOCAL_MODEL, LOCAL_CONTEXT)
        except Exception as exc:
            result = {"status": "failed", "error": str(exc) or type(exc).__name__}
        if result["status"] == "done":
            career_log(f"{result['score']}/5 in {result['minutes']:.0f} min → {result['report']}")
            try:
                career_ops.merge_tracker(root, career_log)
                apply.after_evaluation(root, OUTPUT_DIR, job_id)
            except Exception as exc:
                career_log(f"The tracker could not be updated: {exc}")
        else:
            career_log(f"evaluation failed: {result['error']}")
            with EVAL_LOCK:
                EVAL["failed"][job_id] = result["error"]


def career_ops_state(root, **extra):
    if not career_ops.is_ready(root):
        return {"ready": False, "sent": [], "results": {}, "waiting": [], "evaluation": None, **extra}
    with EVAL_LOCK:
        evaluation = {
            "model": LOCAL_MODEL,
            "running": EVAL["running"],
            "paused": EVAL["paused"],
            "current": EVAL["current"],
            "elapsed": round(time.time() - EVAL["started"]) if EVAL["current"] else 0,
            "queue": list(EVAL["queue"]),
            "failed": dict(EVAL["failed"]),
        }
    evaluation["problems"] = [] if evaluation["running"] else career_ops.local_problems(root, LOCAL_MODEL)
    return {
        "ready": True,
        "sent": sorted(career_ops.sent_ids(root)),
        "results": career_ops.results(root),
        "waiting": sorted(career_ops.waiting(root)),
        "evaluation": evaluation,
        **extra,
    }


def resume_evaluation(root):
    if not career_ops.is_ready(root):
        return
    waiting = list(career_ops.waiting(root))
    if waiting and not career_ops.local_problems(root, LOCAL_MODEL):
        career_log(f"{len(waiting)} sent {'job is' if len(waiting) == 1 else 'jobs are'} still waiting and will be evaluated now")
        queue_evaluation(root, waiting)


class Handler(BaseHTTPRequestHandler):
    args = None
    career_ops_dir = CAREER_OPS_DIR
    settings_file = SETTINGS_FILE
    places = PLACES
    files = {
        "/": (VIEWER, "text/html"),
        "/viewer.html": (VIEWER, "text/html"),
        "/settings.js": (ROOT / "settings.js", "text/javascript"),
        "/vendor/leaflet/leaflet.js": (ROOT / "vendor" / "leaflet" / "leaflet.js", "text/javascript"),
        "/vendor/leaflet/leaflet.css": (ROOT / "vendor" / "leaflet" / "leaflet.css", "text/css"),
        "/output/jobs.js": (JS_FILE, "text/javascript"),
    }

    def reply(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, data, status=200):
        self.reply(json.dumps(data).encode("utf-8"), "application/json", status)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length)) if 0 < length <= 1_000_000 else None
        except ValueError:
            return None

    def is_local(self):
        own = (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in own and (not origin or origin.removeprefix("http://") in own)

    def do_GET(self):
        url = urlsplit(self.path)
        if not self.is_local():
            return self.send_error(403)
        if url.path == "/api/status":
            return self.reply_json(STATE)
        if url.path == "/api/career-ops":
            return self.reply_career_ops()
        if url.path == "/api/career-ops/report":
            return self.reply_report(parse_qs(url.query))
        if url.path == "/api/apply":
            return self.reply_json(apply_state(self.career_ops_dir))
        if url.path == "/api/settings":
            return self.reply_settings()
        if url.path == "/api/places":
            return self.find_places(parse_qs(url.query))
        if url.path == "/api/places/nearest":
            return self.nearest_place(parse_qs(url.query))
        file, content_type = self.files.get(url.path, (None, None))
        if file is None or not file.exists():
            return self.send_error(404)
        self.reply(file.read_bytes(), content_type)

    def do_POST(self):
        if not self.is_local():
            return self.send_error(403)
        if self.path == "/api/career-ops":
            return self.send_to_career_ops()
        if self.path == "/api/career-ops/evaluate":
            return self.evaluate_sent()
        if self.path == "/api/apply":
            return self.start_apply()
        if self.path.startswith("/api/apply/"):
            return self.apply_command(self.path.rsplit("/", 1)[1])
        if self.path == "/api/settings":
            return self.save_settings()
        if self.path != "/api/scrape":
            return self.send_error(404)
        if not config.ready(config.load(self.settings_file)):
            return self.reply_json({"error": config.NOT_READY}, 409)
        start_scrape(self.args)
        self.reply_json(STATE)

    def reply_settings(self):
        offered = [
            {"name": name, "label": label, "countries": sorted(COUNTRIES[name]) if name in COUNTRIES else None}
            for name, label in config.SOURCES.items()
        ]
        self.reply_json({"settings": config.load(self.settings_file), "sources": offered, "running": STATE["running"], "directory": DIRECTORY.status()})

    def save_settings(self):
        data = self.read_json()
        with STATE_LOCK:
            if STATE["running"]:
                return self.reply_json({"errors": ["A scrape is running. Save again when it has finished."]}, 409)
            settings, errors = config.validate(data)
            if errors:
                return self.reply_json({"errors": errors}, 400)
            try:
                config.save(self.settings_file, settings)
                db, generated = read_db(title_rules(settings))
                if generated:
                    save(db, generated, settings)
            except OSError as exc:
                return self.reply_json({"errors": [f"Saving failed: {exc}"]}, 500)
        DIRECTORY.start(settings)
        self.reply_json({"settings": settings})

    def find_places(self, query):
        text = " ".join((query.get("q") or [""])[0].split())
        if not text or len(text) > config.MAX_TEXT:
            return self.reply_json({"error": "Type the name of a city."}, 400)
        try:
            found = self.places.search(text)
        except places.PlaceError as exc:
            return self.reply_json({"error": str(exc)}, 502)
        self.reply_json({"places": found})

    def nearest_place(self, query):
        try:
            lat, lon = float(query["lat"][0]), float(query["lon"][0])
        except (KeyError, ValueError):
            lat = lon = float("nan")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return self.reply_json({"error": "That is not a position on the map."}, 400)
        try:
            found = self.places.nearest(lat, lon)
        except places.PlaceError as exc:
            return self.reply_json({"error": str(exc)}, 502)
        self.reply_json({"place": found})

    def reply_career_ops(self, **result):
        self.reply_json(career_ops_state(self.career_ops_dir, **result))

    def send_to_career_ops(self):
        data = self.read_json()
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            return self.send_error(400)
        root, new, error = self.career_ops_dir, [], None
        if career_ops.is_ready(root):
            try:
                new = career_ops.send(root, jobs, datetime.now().date().isoformat())
            except OSError as exc:
                error = str(exc) or type(exc).__name__
            if new and not career_ops.local_problems(root, LOCAL_MODEL):
                queue_evaluation(root, new)
        self.reply_career_ops(new=new, error=error)

    def evaluate_sent(self):
        data = self.read_json()
        ids = data.get("ids") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            return self.send_error(400)
        root = self.career_ops_dir
        if career_ops.is_ready(root) and not career_ops.local_problems(root, LOCAL_MODEL):
            waiting = career_ops.waiting(root)
            queue_evaluation(root, [job_id for job_id in ids if job_id in waiting])
        self.reply_career_ops()

    def start_apply(self):
        data = self.read_json()
        raw = data.get("job") if isinstance(data, dict) else None
        job = career_ops.clean(raw)
        if job is None:
            return self.send_error(400)
        root = self.career_ops_dir
        direct = raw.get("apply_url")
        job["apply_url"] = direct if isinstance(direct, str) and re.fullmatch(r"https?://\S+", direct) else None
        with APPLY_LOCK:
            if applying():
                return self.reply_json(apply_state(root, error="Another application is running."), 409)
            if not career_ops.is_ready(root):
                return self.reply_json(apply_state(root, error=f"There is no career-ops in {root}."), 409)
            problems = apply.problems(root, LOCAL_MODEL)
            if problems:
                return self.reply_json(apply_state(root, error=problems[0]), 409)
            if not data.get("confirmed"):
                warnings = []
                if apply_rules.blacklisted(root, job["company"], apply_rules.start_url(job)):
                    warnings.append(f"{job['company'] or 'This company'} is on your blacklist in data/blacklist.md.")
                score = (career_ops.results(root).get(job["id"]) or {}).get("score")
                if score and float(score) < 4:
                    warnings.append(f"career-ops scored this job {score}/5 and advises against applying below 4.0.")
                if warnings:
                    return self.reply_json(apply_state(root, warnings=warnings), 409)
            try:
                new = career_ops.send(root, [raw], datetime.now().date().isoformat())
            except OSError:
                new = []
            if new and not career_ops.local_problems(root, LOCAL_MODEL):
                queue_evaluation(root, new)
            APPLY["session"] = apply.Session(job, root, OUTPUT_DIR, LOCAL_MODEL)
            APPLY["session"].start()
        self.reply_json(apply_state(root))

    def apply_command(self, name):
        kinds = {"answer": "answers", "continue": "continue", "submit": "submit", "confirm": "confirm", "cancel": "cancel"}
        session, data = APPLY["session"], self.read_json()
        if name not in kinds or session is None:
            return self.send_error(404)
        payload = data.get("answers") if isinstance(data, dict) else None
        error = session.command(kinds[name], payload)
        self.reply_json(apply_state(self.career_ops_dir, error=error), 409 if error else 200)

    def reply_report(self, query):
        job_id = (query.get("id") or [""])[0]
        text = career_ops.report_text(self.career_ops_dir, job_id) if career_ops.ID_RE.fullmatch(job_id) else None
        if text is None:
            return self.send_error(404)
        self.reply_json({"report": text})

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False


def serve(args):
    url = f"http://127.0.0.1:{PORT}/"
    Handler.args = args
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"Already running: {url}")
        if not args.no_open:
            webbrowser.open(url)
        return

    settings = config.load(SETTINGS_FILE)
    db, generated = read_db(title_rules(settings))
    if generated:
        save(db, generated, settings)
    print(f"Viewer: {url}  (Ctrl+C to quit)", flush=True)
    resume_evaluation(Handler.career_ops_dir)
    DIRECTORY.start(settings)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Beendet.")


def evaluate_inbox(model):
    if not career_ops.is_ready(CAREER_OPS_DIR):
        print(f"There is no career-ops in {CAREER_OPS_DIR}.")
        sys.exit(1)
    problems = career_ops.local_problems(CAREER_OPS_DIR, model)
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    try:
        _, failed, _ = career_ops.evaluate(CAREER_OPS_DIR, model, LOCAL_CONTEXT, lambda text: print(text, flush=True))
    except KeyboardInterrupt:
        print("Stopped. Jobs that were not evaluated stay in the inbox.")
        sys.exit(130)
    sys.exit(1 if failed else 0)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="Scrape job boards and browse the results")
    p.add_argument("--scrape", action="store_true", help="scrape in the terminal only, without the viewer")
    p.add_argument("--hours", type=int, help="only jobs posted in the last N hours, instead of the posting age in the search settings")
    p.add_argument("--sites", nargs="+", help="sources to query, default: those chosen in the search settings")
    p.add_argument("--fast", action="store_true", help="do not load job descriptions after the search")
    p.add_argument("--csv", action="store_true", help="with --scrape: also write output/jobs.csv")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.add_argument("--evaluate", action="store_true", help="evaluate the jobs in the career-ops inbox with a local model")
    p.add_argument("--model", default=LOCAL_MODEL, help=f"with --evaluate: Ollama model to use, default {LOCAL_MODEL}")
    args = p.parse_args()

    if args.evaluate:
        return evaluate_inbox(args.model)
    if not args.scrape:
        return serve(args)

    settings = config.load(SETTINGS_FILE)
    if not config.ready(settings):
        print(config.NOT_READY)
        sys.exit(1)
    run_scrape(settings, args.sites or settings["sites"], args.hours or settings["hours"], args.fast)
    if args.csv:
        import pandas as pd
        db, _ = read_db(title_rules(settings))
        rows = [{**j, "links": " ".join(j["links"].values()), "terms": ", ".join(j["terms"])} for j in db.values()]
        pd.DataFrame(rows).to_csv(OUTPUT_DIR / "jobs.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
