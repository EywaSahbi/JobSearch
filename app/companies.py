import html
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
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

JOIN_PAGES = 20

SMARTRECRUITERS_API = "https://api.smartrecruiters.com/v1/companies"
JOIN_API = "https://join.com/api/public/companies"
JOIN_INTERVALS = {"PER_YEAR": "yearly", "PER_MONTH": "monthly", "PER_HOUR": "hourly"}
NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
SOFTGARDEN_LINK = re.compile(r'href="(?:\.\./)?(job/\d+/[^"?]*)[^"]*"[^>]*>(.*?)</a>', re.S)
SOFTGARDEN_CITY = re.compile(r'<span class="location-view-item">(.*?)</span>', re.S)
RECRUITEE_PATH = re.compile(r"/(?:l/[a-z]{2}/)?o/[^/]+")
TEAMTAILOR_PATH = re.compile(r"/jobs/\d+-")
ATS_LINK = re.compile(
    r"""https?://[^\s"'<>]*(?:jobs\.personio\.(?:de|com)|smartrecruiters\.com|myworkdayjobs\.com|recruitee\.com|"""
    r"""teamtailor\.com|greenhouse\.io|lever\.co|join\.com/companies|softgarden\.io)[^\s"'<>]*"""
)
SPLIT = re.compile(r"[,/;|()]|\s[-–]\s")
NOISE = re.compile(r"\b(?:office|standort|büro|buero|niederlassung|headquarters|hq|campus|remote|hybrid|home ?office)\b", re.I)
WORD = re.compile(r"[a-z0-9äöüß]+")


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


def posting(title, company, cities, url, country=None, posted=None, remote=False, description=None, point=None, pay=None):
    return {
        "pay": pay or {},
        "title": " ".join(html.unescape(title or "").split()),
        "company": company or "",
        "cities": [city for city in cities if isinstance(city, str) and city.strip()],
        "url": url,
        "country": (country or "").strip().lower() or None,
        "date": posted or None,
        "remote": bool(remote),
        "description": description or None,
        "point": point,
    }


def day(text):
    return (text or "")[:10] or None


def fetch_personio(item, terms, countries):
    root = ElementTree.fromstring(sources.get(item["base"] + "/xml", params={"language": "de"}).content)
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
            posted=day(position.findtext("createdAt")),
            remote=any("remote" in office.lower() for office in offices),
            description=description,
        ))
    return found


def fetch_smartrecruiters(item, terms, countries):
    found = []
    for country in sorted(countries) or [None]:
        offset = 0
        for _ in range(LIST_PAGES):
            params = {"limit": 100, "offset": offset, **({"country": country} if country else {})}
            data = sources.get(f"{SMARTRECRUITERS_API}/{item['id']}/postings", params=params).json()
            for job in data.get("content") or []:
                where = job.get("location") or {}
                try:
                    point = (float(where["latitude"]), float(where["longitude"]))
                except (KeyError, TypeError, ValueError):
                    point = None
                found.append(posting(
                    job.get("name"), (job.get("company") or {}).get("name"), [where.get("city")],
                    f"https://jobs.smartrecruiters.com/{item['id']}/{job.get('id')}",
                    country=where.get("country"), posted=day(job.get("releasedDate")),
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
                info = sources.get(api + path, headers=headers).json().get("jobPostingInfo") or {}
                cities = [info.get("location")] + list(info.get("additionalLocations") or [])
                found.append(posting(
                    info.get("title") or job.get("title"), None, cities,
                    info.get("externalUrl") or f"https://{host}/{site}{path}",
                    posted=day(info.get("startDate")), description=info.get("jobDescription"),
                    remote=any("remote" in (city or "").lower() for city in cities),
                ))
            if len(jobs) < 20:
                break
    return found


def fetch_recruitee(item, terms, countries):
    data = sources.get(item["base"] + "/api/offers/").json()
    return [
        posting(
            job.get("title"), job.get("company_name"),
            [job.get("city")] + [place.get("city") for place in job.get("locations") or [] if isinstance(place, dict)],
            job.get("careers_url"), country=job.get("country_code"), posted=day(job.get("published_at")),
            remote=job.get("remote"), description=(job.get("description") or "") + (job.get("requirements") or ""),
        )
        for job in data.get("offers") or []
        if job.get("careers_url")
    ]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def fetch_teamtailor(item, terms, countries):
    root = ElementTree.fromstring(sources.get(item["base"] + "/jobs.rss").content)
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
            country=(fields.get("country") or [None])[0], posted=posted,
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
    data = sources.get(f"{api}/v1/boards/{name}/jobs", params={"content": "true"}).json()
    found = []
    for job in data.get("jobs") or []:
        cities = [(job.get("location") or {}).get("name")] + [office.get("location") or office.get("name") for office in job.get("offices") or []]
        found.append(posting(
            job.get("title"), job.get("company_name"), cities, job.get("absolute_url"),
            posted=day(job.get("first_published") or job.get("updated_at")),
            remote=any("remote" in (city or "").lower() for city in cities),
            description=html.unescape(job.get("content") or ""),
        ))
    return [job for job in found if job["url"]]


def fetch_lever(item, terms, countries):
    name, eu = board(item)
    api = "https://api.eu.lever.co" if eu else "https://api.lever.co"
    found = []
    for job in sources.get(f"{api}/v0/postings/{name}", params={"mode": "json"}).json():
        categories = job.get("categories") or {}
        lists = "".join(f"<h3>{html.escape(part.get('text') or '')}</h3><ul>{part.get('content') or ''}</ul>" for part in job.get("lists") or [])
        created = job.get("createdAt")
        found.append(posting(
            job.get("text"), None, categories.get("allLocations") or [categories.get("location")], job.get("hostedUrl"),
            country=job.get("country"),
            posted=datetime.fromtimestamp(created / 1000, timezone.utc).date().isoformat() if isinstance(created, (int, float)) else None,
            remote=job.get("workplaceType") == "remote",
            description=(job.get("description") or "") + lists + (job.get("additional") or ""),
        ))
    return [job for job in found if job["url"]]


def join_pay(job):
    low, high = job.get("salaryAmountFrom") or {}, job.get("salaryAmountTo") or {}
    interval = JOIN_INTERVALS.get(job.get("salaryFrequency"))
    if not (job.get("settings") or {}).get("showSalary") or not low.get("amount") or not interval:
        return None
    return {
        "min_amount": low["amount"] / 100,
        "max_amount": (high.get("amount") or low["amount"]) / 100,
        "currency": low.get("currency") or "EUR",
        "interval": interval,
    }


def fetch_join(item, terms, countries):
    if not item.get("join_id"):
        match = NEXT_DATA.search(sources.get(item["base"]).text)
        props = (json.loads(match.group(1)).get("props") or {}).get("pageProps") or {} if match else {}
        # JOIN serves two page versions: the company sits in pageData or in initialState.
        company = (props.get("pageData") or {}).get("company") or (props.get("initialState") or {}).get("company") or {}
        if not company.get("id"):
            raise ValueError("JOIN company page without company data")
        item["join_id"], item["join_name"] = company["id"], company.get("name")
    found = []
    for number in range(1, JOIN_PAGES + 1):
        data = sources.get(f"{JOIN_API}/{item['join_id']}/jobs", params={"page": number, "pageSize": 5}).json()
        for job in data.get("items") or []:
            city = job.get("city") or {}
            point = (city["lat"], city["lng"]) if isinstance(city.get("lat"), (int, float)) and isinstance(city.get("lng"), (int, float)) else None
            if job.get("idParam"):
                found.append(posting(
                    job.get("title"), item.get("join_name"), [city.get("cityName")], f"{item['base']}/{job['idParam']}",
                    country=city.get("countryCode") or (job.get("country") or {}).get("iso3166"), posted=day(job.get("createdAt")),
                    remote=job.get("workplaceType") == "REMOTE", point=point, pay=join_pay(job),
                ))
        if not data.get("items") or number >= ((data.get("pagination") or {}).get("pageCount") or 1):
            break
    return found


def fetch_softgarden(item, terms, countries):
    page = sources.get(item["base"] + "/de/vacancies").text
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
    "join": fetch_join,
    "softgarden": fetch_softgarden,
}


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
            name = " ".join(NOISE.sub(" ", part).split())
            if len(name) > 1 and name.lower() not in skip and name not in names:
                names.append(name)
    return names


def same_country(job, location):
    return job["country"] is None or job["country"] in (location["country"], location.get("country_name", "").lower())


def place_of(job, checks, skip):
    names = city_names(job["cities"], skip)
    for location, inside in checks:
        if not same_country(job, location):
            continue
        if job["point"]:
            if geo.distance((location["lat"], location["lon"]), job["point"]) <= location["radius_km"]:
                return location, names[0] if names else ""
            continue
        for name in names:
            if inside(name):
                return location, name
    if job["remote"] and job["country"]:
        location = next((location for location, _ in checks if same_country(job, location)), None)
        if location:
            return location, names[0] if names else ""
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
    item = sources.job_posting(sources.get(url).text)
    if not item:
        return {}
    return {
        "description": sources.markdown(html.unescape(item["description"])),
        "job_type": sources.employment(item),
        "date_posted": day(item.get("datePosted")),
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

    def collect(self, settings, places, today, skip, progress=lambda done, total, name: None):
        items = self.active(settings.get("companies") or [], today)
        countries = {location["country"] for location in settings["locations"]}
        results, failed = {}, []
        with ThreadPoolExecutor(WORKERS) as pool:
            jobs = {pool.submit(FETCH[item["system"]], item, settings["terms"], countries): item for item in items}
            for done, future in enumerate(as_completed(jobs), 1):
                item = jobs[future]
                progress(done, len(items), item.get("name") or item["id"])
                try:
                    results[key_of(item)] = future.result()
                except Exception:
                    failed.append(item)
        checks = [(location, places.within(location)) for location in settings["locations"]]
        rows = []
        with self.lock:
            for item in items:
                key = key_of(item)
                if key not in results:
                    item["failures"] = item.get("failures", 0) + 1
                    continue
                item["failures"] = 0
                matched = 0
                for job in results[key]:
                    term = term_of(job["title"], settings["terms"])
                    where = term and job["url"] and place_of(job, checks, skip)
                    if not where:
                        continue
                    location, city = where
                    company = item.get("name") or job["company"] or item["id"]
                    if not item.get("name") and job["company"]:
                        item["name"] = job["company"]
                    row = sources.row(
                        "companies", job["title"], company, city, job["url"], job["date"],
                        is_remote=job["remote"],
                        description=sources.markdown(job["description"]) if job["description"] else None,
                        **job["pay"],
                    )
                    row["location"] = ", ".join(part for part in (city, location.get("country_name")) if part)
                    rows.append((row, term))
                    matched += 1
                if matched:
                    item["last_match"] = today
        return rows, failed, len(items)
