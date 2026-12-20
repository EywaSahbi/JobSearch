import html
import json
import os
import queue
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

import requests

import places as geo
import sources

SYSTEMS = {
    "personio": "Personio",
    "smartrecruiters": "SmartRecruiters",
    "workday": "Workday",
    "recruitee": "Recruitee",
    "teamtailor": "Teamtailor",
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "join": "JOIN",
    "softgarden": "Softgarden",
}
WORKERS = 6
LIST_PAGES = 10
WORKDAY_PAGES = 5
FORGET_DAYS = 60
UNKNOWN_DAYS = 30
MAX_FAILURES = 3
MAX_PROBES = 20

JOIN_PAGES = 40
PACE = {"greenhouse": 0.2, "personio": 1.0, "recruitee": 0.5}
LIMIT_WAITS = (30, 60, 120)
REFUSED_FOR = 900

SMARTRECRUITERS_API = "https://api.smartrecruiters.com/v1/companies"
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board"
JOIN_DATA = re.compile(r'<script[^>]*id="island-page-data"[^>]*>(.*?)</script>', re.S)
PAGE_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S)
TITLE_EXTRA = re.compile(r"^(?:jobs (?:bei|at|@)|(?:karriere|career) ?(?:board|seite|site|page) \|)\s*|\s+(?:jobs|job board|careers|stellenportal|karriereportal)$", re.I)
TITLED = {"ashby", "lever", "personio", "softgarden"}
SOFTGARDEN_LINK = re.compile(r'href="(?:\.\./)?(job/\d+/[^"?]*)[^"]*"[^>]*>(.*?)</a>', re.S)
SOFTGARDEN_CITY = re.compile(r'<span class="location-view-item">(.*?)</span>', re.S)
RECRUITEE_PATH = re.compile(r"/(?:l/[a-z]{2}/)?o/[^/]+")
TEAMTAILOR_PATH = re.compile(r"/jobs/\d+-")
ATS_LINK = re.compile(
    r"""https?://[^\s"'<>]*(?:jobs\.personio\.(?:de|com)|smartrecruiters\.com|myworkdayjobs\.com|recruitee\.com|"""
    r"""teamtailor\.com|greenhouse\.io|lever\.co|ashbyhq\.com|join\.com/companies|softgarden\.io)[^\s"'<>]*"""
)
SPLIT = re.compile(r"[,/;|()_]|\s[-–]\s")
NOISE = re.compile(r"\b(?:office|standort|büro|buero|niederlassung|headquarters|hq|campus|remote|hybrid|home ?office|region|raum|großraum)\b", re.I)
EDGES = re.compile(r"^[\W_]+|[\W_]+$")
WORD = re.compile(r"[a-z0-9äöüß]+")
LOCAL = threading.local()
TURN = threading.Lock()
NEXT = {}
REFUSED = {}


class Refused(requests.RequestException):
    pass


def wait_turn(owner):
    with TURN:
        now = time.monotonic()
        if REFUSED.get(owner, 0) > now:
            raise Refused(f"{owner} accepts no more requests right now")
        at = max(now, NEXT.get(owner, 0))
        NEXT[owner] = at + PACE.get(owner, 0)
    time.sleep(at - now)


def get(url, **kwargs):
    if not hasattr(LOCAL, "session"):
        LOCAL.session = requests.Session()
    owner = (urlsplit(url).hostname or "").split(".")[-2:][0]
    for wait in (*LIMIT_WAITS, None):
        wait_turn(owner)
        try:
            return sources.get(url, LOCAL.session, **kwargs)
        except requests.HTTPError as exc:
            if exc.response.status_code != 429:
                raise
        with TURN:
            if wait is None:
                REFUSED[owner] = time.monotonic() + REFUSED_FOR
            else:
                NEXT[owner] = max(NEXT.get(owner, 0), time.monotonic() + wait)
    raise Refused(f"{owner} accepts no more requests right now")


def entry(system, ident, base):
    return {"system": system, "id": ident, "base": base}


def key_of(item):
    return f"{item['system']}:{item['id']}"


def detect(url):
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower()
    path = [part for part in parts.path.split("/") if part]
    if parts.scheme not in ("http", "https") or not host:
        return None
    match = re.fullmatch(r"([a-z0-9-]+)\.jobs\.personio\.(?:de|com)", host)
    if match:
        return entry("personio", match.group(1), f"https://{host}")
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and path and path[0] != "oneclick-ui":
        return entry("smartrecruiters", path[0], f"https://jobs.smartrecruiters.com/{path[0]}")
    if re.fullmatch(r"[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com", host) and path and path[0] != "wday":
        site = path[1] if re.fullmatch(r"[a-z]{2}-[A-Z]{2}", path[0]) and len(path) > 1 else path[0]
        return entry("workday", f"{host}/{site}", f"https://{host}/{site}")
    if re.fullmatch(r"[a-z0-9-]+\.recruitee\.com", host):
        return entry("recruitee", host, f"https://{host}")
    if re.fullmatch(r"[a-z0-9-]+\.teamtailor\.com", host):
        return entry("teamtailor", host, f"https://{host}")
    match = re.fullmatch(r"(?:job-)?boards(\.eu)?\.greenhouse\.io", host)
    if match:
        board = (parse_qs(parts.query).get("for") or [None])[0] or (path[0] if path and path[0] != "embed" else None)
        if board:
            return entry("greenhouse", ("eu:" if match.group(1) else "") + board, f"https://{host}/{board}")
    match = re.fullmatch(r"jobs(\.eu)?\.lever\.co", host)
    if match and path:
        return entry("lever", ("eu:" if match.group(1) else "") + path[0], f"https://{host}/{path[0]}")
    if host == "jobs.ashbyhq.com" and path:
        return entry("ashby", path[0], f"https://{host}/{path[0]}")
    if host in ("join.com", "www.join.com") and len(path) >= 2 and path[0] == "companies":
        return entry("join", path[1], f"https://join.com/companies/{path[1]}")
    match = re.fullmatch(r"([a-z0-9-]+)\.softgarden\.io", host)
    if match and match.group(1) not in ("app", "www", "api", "jobdb", "static"):
        return entry("softgarden", match.group(1), f"https://{host}")
    return None


def worth_probing(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return host.endswith("softgarden.de") or bool(RECRUITEE_PATH.search(parts.path) or TEAMTAILOR_PATH.search(parts.path))


def try_recruitee(origin, host):
    res = requests.get(origin + "/api/offers/", headers={"User-Agent": sources.USER_AGENT}, timeout=sources.TIMEOUT)
    if res.ok and "json" in res.headers.get("content-type", "") and "offers" in res.json():
        return entry("recruitee", host, origin)
    return None


def try_teamtailor(origin, host):
    res = requests.get(origin + "/jobs.rss", headers={"User-Agent": sources.USER_AGENT}, timeout=sources.TIMEOUT)
    if res.ok and "teamtailor" in res.text[:3000].lower():
        return entry("teamtailor", host, origin)
    return None


def probe(url, deep=False):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    origin = f"{parts.scheme}://{parts.netloc}"
    try:
        if host.endswith("softgarden.de"):
            return detect(sources.get(url).url)
        if deep or RECRUITEE_PATH.search(parts.path):
            found = try_recruitee(origin, host)
            if found:
                return found
        if deep or TEAMTAILOR_PATH.search(parts.path):
            found = try_teamtailor(origin, host)
            if found:
                return found
        if deep:
            page = sources.get(url).text
            for link in ATS_LINK.findall(page):
                found = detect(html.unescape(link))
                if found:
                    return found
    except (requests.RequestException, ValueError):
        return None
    return None


def posting(title, company, cities, url, country=None, posted=None, remote=False, description=None, point=None, at=None, approx=False):
    return {
        "title": " ".join(html.unescape(title or "").split()),
        "company": company or "",
        "cities": [city for city in cities if isinstance(city, str) and city.strip()],
        "url": url,
        "country": (country or "").strip().lower() or None,
        "date": posted or None,
        "posted_at": at,
        "posted_approx": bool(at and approx),
        "remote": bool(remote),
        "description": description or None,
        "point": point,
    }


def day(text):
    return (text or "")[:10] or None


def fetch_personio(item, terms, countries):
    root = ElementTree.fromstring(get(item["base"] + "/xml", params={"language": "de"}).content)
    found = []
    for position in root.iter("position"):
        offices = [office.text for office in position.iter("office") if office.text]
        description = "".join(
            f"<h3>{html.escape(part.findtext('name') or '')}</h3>{part.findtext('value') or ''}"
            for part in position.iter("jobDescription")
        )
        found.append(posting(
            position.findtext("name"), position.findtext("subcompany"), offices,
            f"{item['base']}/job/{position.findtext('id')}",
            posted=day(position.findtext("createdAt")), at=sources.stamp(position.findtext("createdAt")),
            remote=any("remote" in office.lower() for office in offices),
            description=description,
        ))
    return found


def fetch_smartrecruiters(item, terms, countries):
    found = []
    for country in sorted(countries) or [None]:
        offset = 0
        for _ in range(LIST_PAGES if terms else 1):
            params = {"limit": 100, "offset": offset, **({"country": country} if country else {})}
            data = get(f"{SMARTRECRUITERS_API}/{item['id']}/postings", params=params).json()
            for job in data.get("content") or []:
                where = job.get("location") or {}
                try:
                    point = (float(where["latitude"]), float(where["longitude"]))
                except (KeyError, TypeError, ValueError):
                    point = None
                found.append(posting(
                    job.get("name"), (job.get("company") or {}).get("name"), [where.get("city")],
                    f"https://jobs.smartrecruiters.com/{item['id']}/{job.get('id')}",
                    country=where.get("country"), posted=day(job.get("releasedDate")), at=sources.stamp(job.get("releasedDate")),
                    remote=where.get("remote"), point=point,
                ))
            offset += 100
            if offset >= (data.get("totalFound") or 0):
                break
    return found


def fetch_workday(item, terms, countries):
    host, site = item["id"].split("/", 1)
    api = f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}"
    headers = {"User-Agent": sources.USER_AGENT, "Accept": "application/json"}
    found, seen = [], set()
    for term in terms:
        for page in range(WORKDAY_PAGES):
            body = {"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": term}
            res = requests.post(api + "/jobs", json=body, headers=headers, timeout=sources.TIMEOUT)
            res.raise_for_status()
            jobs = res.json().get("jobPostings") or []
            for job in jobs:
                path = job.get("externalPath")
                if not path or path in seen or not term_of(job.get("title"), terms):
                    continue
                seen.add(path)
                try:
                    info = get(api + path, headers=headers).json().get("jobPostingInfo") or {}
                except ValueError:
                    info = {}
                cities = [info.get("location") or job.get("locationsText")] + list(info.get("additionalLocations") or [])
                found.append(posting(
                    info.get("title") or job.get("title"), None, cities,
                    info.get("externalUrl") or f"https://{host}/{site}{path}",
                    posted=day(info.get("startDate")), at=sources.stamp(info.get("startDate")), description=info.get("jobDescription"),
                    remote=any("remote" in (city or "").lower() for city in cities),
                ))
            if len(jobs) < 20:
                break
    return found


def fetch_recruitee(item, terms, countries):
    data = get(item["base"] + "/api/offers/").json()
    return [
        posting(
            job.get("title"), job.get("company_name"),
            [job.get("city")] + [place.get("city") for place in job.get("locations") or [] if isinstance(place, dict)],
            job.get("careers_url"), country=job.get("country_code"), posted=day(job.get("published_at")), at=sources.stamp(job.get("published_at")),
            remote=job.get("remote"), description=(job.get("description") or "") + (job.get("requirements") or ""),
        )
        for job in data.get("offers") or []
        if job.get("careers_url")
    ]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def fetch_teamtailor(item, terms, countries):
    root = ElementTree.fromstring(get(item["base"] + "/jobs.rss").content)
    found = []
    for job in root.iter("item"):
        fields = {}
        for element in job.iter():
            if element.text and element.text.strip():
                fields.setdefault(local_name(element.tag), []).append(element.text.strip())
        try:
            posted = parsedate_to_datetime(fields["pubDate"][0]).date().isoformat()
        except (KeyError, TypeError, ValueError):
            posted = None
        found.append(posting(
            (fields.get("title") or [""])[0], None, fields.get("city") or [], (fields.get("link") or [""])[0],
            country=(fields.get("country") or [None])[0], posted=posted, at=sources.stamp((fields.get("pubDate") or [None])[0]),
            remote=(fields.get("remoteStatus") or [""])[0] == "fully",
            description=(fields.get("description") or [None])[0],
        ))
    return [job for job in found if job["url"]]


def board(item):
    eu, _, name = item["id"].rpartition(":")
    return name, bool(eu)


def fetch_greenhouse(item, terms, countries):
    name, eu = board(item)
    api = "https://boards-api.eu.greenhouse.io" if eu else "https://boards-api.greenhouse.io"
    data = get(f"{api}/v1/boards/{name}/jobs", params={"content": "true"} if terms else {}).json()
    found = []
    for job in data.get("jobs") or []:
        cities = [(job.get("location") or {}).get("name")] + [office.get("location") or office.get("name") for office in job.get("offices") or []]
        first = sources.stamp(job.get("first_published"))
        found.append(posting(
            job.get("title"), TITLE_EXTRA.sub("", job.get("company_name") or ""), cities, job.get("absolute_url"),
            posted=day(job.get("first_published") or job.get("updated_at")),
            at=first or sources.stamp(job.get("updated_at")), approx=not first,
            remote=any("remote" in (city or "").lower() for city in cities),
            description=html.unescape(job.get("content") or ""),
        ))
    return [job for job in found if job["url"]]


def fetch_lever(item, terms, countries):
    name, eu = board(item)
    api = "https://api.eu.lever.co" if eu else "https://api.lever.co"
    found = []
    for job in get(f"{api}/v0/postings/{name}", params={"mode": "json"}).json():
        categories = job.get("categories") or {}
        lists = "".join(f"<h3>{html.escape(part.get('text') or '')}</h3><ul>{part.get('content') or ''}</ul>" for part in job.get("lists") or [])
        created = job.get("createdAt")
        found.append(posting(
            job.get("text"), None, categories.get("allLocations") or [categories.get("location")], job.get("hostedUrl"),
            country=job.get("country"),
            posted=datetime.fromtimestamp(created / 1000, timezone.utc).date().isoformat() if isinstance(created, (int, float)) else None,
            at=sources.stamp(created) if isinstance(created, (int, float)) else None,
            remote=job.get("workplaceType") == "remote",
            description=(job.get("description") or "") + lists + (job.get("additional") or ""),
        ))
    return [job for job in found if job["url"]]


def fetch_ashby(item, terms, countries):
    found = []
    for job in get(f"{ASHBY_API}/{item['id']}").json().get("jobs") or []:
        if job.get("isListed") is False:
            continue
        address = (job.get("address") or {}).get("postalAddress") or {}
        home = ", ".join(filter(None, (address.get("addressLocality"), address.get("addressCountry"))))
        found.append(posting(
            job.get("title"), None,
            [job.get("location"), home] + [place.get("location") for place in job.get("secondaryLocations") or []],
            job.get("jobUrl"), posted=day(job.get("publishedAt")), at=sources.stamp(job.get("publishedAt")),
            remote=job.get("isRemote") or job.get("workplaceType") == "Remote", description=job.get("descriptionHtml"),
        ))
    return [job for job in found if job["url"]]


def fetch_join(item, terms, countries):
    found = []
    for number in range(1, JOIN_PAGES + 1):
        match = JOIN_DATA.search(get(item["base"], params={"page": number}).text)
        data = (json.loads(match.group(1)).get("pageData") or {}) if match else {}
        if "jobs" not in data:
            raise ValueError("JOIN company page without job data")
        jobs = data["jobs"] or {}
        for job in jobs.get("items") or []:
            city = job.get("city") or {}
            if job.get("idParam"):
                found.append(posting(
                    job.get("title"), (data.get("company") or {}).get("name"), [city.get("cityName")], f"{item['base']}/{job['idParam']}",
                    country=(job.get("country") or {}).get("iso3166") or city.get("countryName"),
                    remote=job.get("workplaceType") == "REMOTE",
                ))
        if not jobs.get("items") or number >= ((jobs.get("pagination") or {}).get("pageCount") or 1):
            break
    return found


def fetch_softgarden(item, terms, countries):
    page = get(item["base"] + "/de/vacancies").text
    found = []
    for block in page.split('<div class="matchElement"')[1:]:
        link = SOFTGARDEN_LINK.search(block)
        if not link:
            continue
        cities = [html.unescape(re.sub(r"<[^>]+>", " ", city)).strip() for city in SOFTGARDEN_CITY.findall(block)]
        found.append(posting(re.sub(r"<[^>]+>", " ", link.group(2)), None, cities, f"{item['base']}/{link.group(1)}"))
    return found


FETCH = {
    "personio": fetch_personio,
    "smartrecruiters": fetch_smartrecruiters,
    "workday": fetch_workday,
    "recruitee": fetch_recruitee,
    "teamtailor": fetch_teamtailor,
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "join": fetch_join,
    "softgarden": fetch_softgarden,
}


def page_name(item):
    if item["system"] not in TITLED:
        return ""
    try:
        match = PAGE_TITLE.search(get(item["base"]).content.decode("utf-8", "replace"))
    except requests.RequestException:
        return ""
    return TITLE_EXTRA.sub("", " ".join(html.unescape(match.group(1)).split())).strip() if match else ""


def read_jobs(item, terms, countries):
    jobs = [job for job in FETCH[item["system"]](item, terms, countries) if job["url"] and term_of(job["title"], terms)]
    if jobs and not item.get("name"):
        item["name"] = page_name(item) or jobs[0]["company"]
    return jobs


class Reader:
    def __init__(self, terms, countries):
        self.terms = terms
        self.countries = countries
        self.items = {}
        self.lines = {}
        self.done = queue.SimpleQueue()

    def add(self, items):
        for item in items:
            if key_of(item) in self.items:
                continue
            self.items[key_of(item)] = item
            line, workers = self.lines.setdefault(item["system"], (queue.SimpleQueue(), []))
            line.put(item)
            if len(workers) < WORKERS:
                workers.append(threading.Thread(target=self.work, args=(line,), daemon=True))
                workers[-1].start()

    def work(self, line):
        while True:
            item = line.get()
            if item is None:
                return
            try:
                self.done.put((item, read_jobs(item, self.terms, self.countries), None))
            except Exception as exc:
                self.done.put((item, [], exc))

    def results(self):
        for _ in range(len(self.items)):
            yield self.done.get()
        for line, workers in self.lines.values():
            for _ in workers:
                line.put(None)


def words(text):
    return WORD.findall((text or "").lower())


def term_of(title, terms):
    found = words(title)
    flat = "".join(found)
    for term in terms:
        parts = words(term)
        if parts and ("".join(parts) in flat or all(any(word.startswith(part) for word in found) for part in parts)):
            return term
    return None


def city_names(cities, skip):
    names = []
    for text in cities:
        for part in SPLIT.split(text):
            name = EDGES.sub("", " ".join(NOISE.sub(" ", part).split()))
            if len(name) > 2 and name.lower() not in skip and name not in names:
                names.append(name)
    return names


def named_countries(text, towns):
    parts = (EDGES.sub("", " ".join(NOISE.sub(" ", part).split())) for part in SPLIT.split(text))
    return {code for code in map(towns.country, parts) if code}


def country_of(job, towns):
    return towns.country(job["country"]) or job["country"]


def text_countries(text, towns, least=0):
    return named_countries(text, towns) or {code for name in city_names([text], ()) for code in towns.countries(name, least)}


def countries_of(job, towns):
    if job["country"]:
        return {country_of(job, towns)}
    return set().union(*(text_countries(text, towns) for text in job["cities"]))


def points_of(job, towns):
    if job["point"]:
        return [job["point"]]
    return [(lat, lon) for name in city_names(job["cities"], ()) for _, lat, lon, _ in towns.find(name)[:1]]


def names_in(job, location, towns, skip):
    found = {text: text_countries(text, towns, geo.FAR_TOWN_FROM) for text in job["cities"]}
    named = set().union(*(named_countries(text, towns) for text in job["cities"]))
    abroad = bool(named) and location["country"] not in named
    return city_names([text for text, codes in found.items() if location["country"] in codes or not (codes or abroad)], skip)


def place_of(job, checks, skip, towns, home=None):
    country = country_of(job, towns)
    known = countries_of(job, towns)
    if not known and home and not city_names(job["cities"], skip):
        known = {home}
    for location, inside in checks:
        if country and country not in (location["country"], location.get("country_name", "").lower()):
            continue
        names = names_in(job, location, towns, skip)
        if job["point"]:
            if geo.distance((location["lat"], location["lon"]), job["point"]) <= location["radius_km"]:
                return location, names[0] if names else ""
            continue
        for name in names:
            if inside(name):
                return location, name
    if job["remote"]:
        for location, _ in checks:
            if location["country"] in known or location.get("country_name", "").lower() in known:
                towns_here = (name for name in names_in(job, location, towns, skip) if location["country"] in towns.countries(name))
                return location, next(towns_here, "")
    return None


def details(url):
    parts = urlsplit(url)
    if parts.hostname == "jobs.smartrecruiters.com":
        company, ident = (parts.path.strip("/").split("/") + [""])[:2]
        data = sources.get(f"{SMARTRECRUITERS_API}/{company}/postings/{ident.split('-')[0]}").json()
        sections = (data.get("jobAd") or {}).get("sections") or {}
        text = "".join(
            f"<h3>{html.escape(section.get('title') or '')}</h3>{section.get('text')}"
            for section in (sections.get(name) or {} for name in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"))
            if section.get("text")
        )
        return {"description": sources.markdown(text) or None}
    item = sources.job_posting(sources.get(url).content.decode("utf-8", "replace"))
    if not item:
        return {}
    return {
        "description": sources.markdown(html.unescape(item["description"])),
        "job_type": sources.employment(item),
        "date_posted": day(item.get("datePosted")),
        "posted_at": sources.stamp(item.get("datePosted")),
    }


def older(text, days, today):
    try:
        return date.fromisoformat(text) < date.fromisoformat(today) - timedelta(days=days)
    except (TypeError, ValueError):
        return True


class Registry:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.probes = 0
        self.data = self.read()

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        return {name: data.get(name) if isinstance(data.get(name), dict) else {} for name in ("companies", "manual", "unknown")}

    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)

    def start(self):
        self.probes = 0

    def known_names(self):
        return {sources.slug(item.get("name") or "") for item in self.data["companies"].values()}

    def add(self, found, name, today, discovered):
        key = key_of(found)
        item = self.data["companies"].setdefault(key, {**found, "name": name or "", "first_seen": today, "last_match": None, "failures": 0})
        if name and not item.get("name"):
            item["name"] = name
        if discovered:
            item["found"] = True
            item["last_found"] = today
        return key

    def learn(self, url, company, today):
        if not isinstance(url, str) or not url.startswith("http"):
            return
        with self.lock:
            found = detect(url)
            if found is None:
                host = (urlsplit(url).hostname or "").lower()
                marker = host if not host.endswith("softgarden.de") else url
                if (not worth_probing(url) or self.probes >= MAX_PROBES or sources.slug(company or "") in self.known_names()
                        or not older(self.data["unknown"].get(marker), UNKNOWN_DAYS, today)):
                    return
                self.probes += 1
                found = probe(url)
                if found is None:
                    self.data["unknown"][marker] = today
                    return
            self.add(found, company, today, True)

    def learn_rows(self, rows, today):
        for row in rows:
            self.learn(row.get("job_url_direct"), row.get("company"), today)

    def active(self, urls, today):
        with self.lock:
            chosen = set()
            for url in list(self.data["manual"]):
                if url not in urls:
                    del self.data["manual"][url]
            for url in urls:
                if not self.data["manual"].get(url):
                    found = detect(url) or probe(url, deep=True)
                    self.data["manual"][url] = self.add(found, None, today, False) if found else None
                if self.data["manual"][url]:
                    chosen.add(self.data["manual"][url])
            for key, item in list(self.data["companies"].items()):
                if key in chosen:
                    continue
                stale = older(max(item.get("last_found") or "", item.get("last_match") or ""), FORGET_DAYS, today)
                if not item.get("found") or stale or item.get("failures", 0) >= MAX_FAILURES:
                    if not any(value == key for value in self.data["manual"].values()):
                        del self.data["companies"][key]
                    continue
                chosen.add(key)
            for marker, seen in list(self.data["unknown"].items()):
                if older(seen, UNKNOWN_DAYS, today):
                    del self.data["unknown"][marker]
            return [self.data["companies"][key] for key in sorted(chosen)]

    def read_ahead(self, settings, today):
        reader = Reader(settings["terms"], {location["country"] for location in settings["locations"]})
        reader.add(self.active(settings.get("companies") or [], today))
        return reader

    def collect(self, reader, settings, places, today, skip, progress=lambda done, total, name: None):
        reader.add(self.active(settings.get("companies") or [], today))
        items = list(reader.items.values())
        results, failed, refused = {}, [], set()
        for done, (item, jobs, error) in enumerate(reader.results(), 1):
            progress(done, len(items), item.get("name") or item["id"])
            if error is None:
                results[key_of(item)] = jobs
                continue
            failed.append(item)
            if isinstance(error, Refused):
                refused.add(key_of(item))
        checks = [(location, places.within(location)) for location in settings["locations"]]
        answering = {key.split(":", 1)[0] for key in results}
        rows = []
        for item in items:
            key = key_of(item)
            if key not in results:
                item["failures"] = item.get("failures", 0) + (item["system"] in answering and key not in refused)
                continue
            item["failures"] = 0
            matched = 0
            for job in results[key]:
                where = place_of(job, checks, skip, places.towns, item.get("home"))
                if not where:
                    continue
                location, city = where
                term = term_of(job["title"], settings["terms"])
                company = item.get("name") or job["company"] or item["id"]
                row = sources.row(
                    "companies", job["title"], company, city, job["url"], job["date"],
                    is_remote=job["remote"],
                    description=sources.markdown(job["description"]) if job["description"] else None,
                    posted_at=job.get("posted_at"),
                    posted_approx=job.get("posted_approx", False),
                    portal=SYSTEMS[item["system"]],
                )
                row["location"] = ", ".join(part for part in (city, location.get("country_name")) if part)
                rows.append((row, term))
                matched += 1
            if matched:
                item["last_match"] = today
        return rows, failed, len(items)
