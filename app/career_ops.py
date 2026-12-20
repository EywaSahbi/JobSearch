import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

SITES = {
    "indeed": "Indeed",
    "linkedin": "LinkedIn",
    "glassdoor": "Glassdoor",
    "arbeitsagentur": "Arbeitsagentur",
    "stepstone": "StepStone",
}
PENDING = ("## Pending", "## Pendientes", "## Offen")
PROCESSED = ("## Processed", "## Procesadas", "## Verarbeitet")
SKELETON = (
    "# Pipeline — Pending URLs\n\n"
    "Paste job URLs below as `- [ ] {url}` then run `/career-ops pipeline`.\n\n"
    "## Pending\n\n"
    "## Processed\n"
)
NO_COMPANY = "Unknown company"
NO_DESCRIPTION = "_No description was loaded for this job. The full text is only on the original posting._"
UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
ID_RE = re.compile(r"[0-9a-f]{12}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
SENT_RE = re.compile(r"-([0-9a-f]{12})\.md$")
OLLAMA = "http://localhost:11434"
EVAL_TIMEOUT = 30 * 60
TRACKER = (
    "# Applications Tracker\n\n"
    "| # | Date | Company | Role | Score | Status | PDF | Report | Notes |\n"
    "|---|------|---------|------|-------|--------|-----|--------|-------|\n"
)
REPORT_RE = re.compile(r"Report saved: (reports/(\d+)-\S*\.md)")
SCORE_RE = re.compile(r"^\*\*Score:\*\*\s*(\d+(?:[.,]\d+)?)\s*/\s*5", re.M)
FRONT_URL_RE = re.compile(r'^url:\s*"?(https?://[^"\s]+)"?\s*$', re.M)
LOCAL_JD_RE = re.compile(r"local:jds/(\S+?-([0-9a-f]{12})\.md)$")
EVALUATED_RE = re.compile(r"^- \[x\] #(\d+) \| local:jds/\S+?-([0-9a-f]{12})\.md \|", re.M)
REPORT_FILE_RE = re.compile(r"(\d+)-.*\.md")
HEADER_RE = re.compile(r"^\*\*(Date|Archetype|Legitimacy|Tool):\*\*\s*(.+?)\s*$", re.M)
PIPELINE_LOCK = threading.Lock()


def is_ready(root):
    return (root / "modes").is_dir() and (root / "package.json").is_file()


def sent_ids(root):
    jds = root / "jds"
    if not jds.is_dir():
        return set()
    return {m.group(1) for m in (SENT_RE.search(f.name) for f in jds.iterdir()) if m}


def one_line(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def clean(job):
    if not isinstance(job, dict):
        return None
    job_id, title = job.get("id"), one_line(job.get("title"))
    if not isinstance(job_id, str) or not ID_RE.fullmatch(job_id) or not title:
        return None
    links = job.get("links") if isinstance(job.get("links"), dict) else {}
    links = {one_line(site): one_line(url) for site, url in links.items()}
    date = one_line(job.get("date_posted"))
    description = job.get("description")
    return {
        "id": job_id,
        "title": title,
        "company": one_line(job.get("company")),
        "location": one_line(job.get("location")),
        "date_posted": date if DATE_RE.fullmatch(date) else "",
        "salary": one_line(job.get("salary")),
        "job_type": one_line(job.get("job_type")),
        "is_remote": bool(job.get("is_remote")),
        "description": description.strip() if isinstance(description, str) else "",
        "links": {site: url for site, url in links.items() if re.fullmatch(r"https?://\S+", url)},
    }


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower().translate(UMLAUTS)).strip("-")


def jd_name(job):
    return f"{slug(job['company'] + ' ' + job['title'])[:80].strip('-')}-{job['id']}.md"


def jd_text(job, today):
    links = job["links"]
    facts = [
        ("Location", job["location"]),
        ("Posted", job["date_posted"]),
        ("Salary", job["salary"]),
        ("Type", job["job_type"]),
        ("Remote", "yes" if job["is_remote"] else ""),
        *((SITES.get(site, site), url) for site, url in links.items()),
    ]
    head = {
        "title": job["title"],
        "company": job["company"],
        "url": next(iter(links.values()), ""),
        "location": job["location"],
        "scraped": today,
        "source": "jobsearch",
    }
    return "\n".join([
        "---",
        *(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in head.items()),
        "---",
        "",
        f"# {job['title']} — {job['company'] or NO_COMPANY}",
        "",
        *(f"- {name}: {value}" for name, value in facts if value),
        "",
        job["description"] or NO_DESCRIPTION,
        "",
    ])


def cell(value):
    for char in "\\[]":
        value = value.replace(char, "\\" + char)
    return value.replace("|", "/")


def pipeline_line(job, name):
    cells = [f"local:jds/{name}", cell(job["company"] or NO_COMPANY), cell(job["title"])]
    if job["location"]:
        cells.append(cell(job["location"]))
    if job["date_posted"]:
        cells.append(f"posted: {job['date_posted']}")
    return "- [ ] " + " | ".join(cells)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def add_pending(path, lines):
    text = path.read_text(encoding="utf-8") if path.exists() else SKELETON
    marker = next((m for m in PENDING if m in text), None)
    if marker is None:
        marker = PENDING[0]
        cut = min((i for i in map(text.find, PROCESSED) if i != -1), default=len(text))
        before = text[:cut].rstrip("\n")
        text = (before + "\n\n" if before else "") + marker + "\n\n" + text[cut:]
    start = text.index(marker) + len(marker)
    end = text.find("\n## ", start)
    end = len(text) if end == -1 else end
    head, tail = text[:end].rstrip("\n"), text[end:].lstrip("\n")
    gap = "\n\n" if head.endswith(marker) else "\n"
    write(path, head + gap + "\n".join(lines) + "\n" + ("\n" + tail if tail else ""))


def send(root, jobs, today):
    known = sent_ids(root)
    files, lines, new = [], [], []
    try:
        for job in map(clean, jobs):
            if job is None or job["id"] in known:
                continue
            name = jd_name(job)
            files.append(root / "jds" / name)
            write(files[-1], jd_text(job, today))
            lines.append(pipeline_line(job, name))
            known.add(job["id"])
            new.append(job["id"])
        if lines:
            with PIPELINE_LOCK:
                add_pending(root / "data" / "pipeline.md", lines)
    except OSError:
        for file in files:
            file.unlink(missing_ok=True)
        raise
    return new


def local_problems(root, model):
    problems = [f"{name} is missing in {root}." for name in ("cv.md", "config/profile.yml") if not (root / name).is_file()]
    if not shutil.which("node"):
        problems.append("Node.js is not installed.")
    elif not (root / "node_modules").is_dir():
        problems.append(f"career-ops is not installed yet: run  npm install  in {root}.")
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as reply:
            names = {item.get("name") for item in json.load(reply).get("models", [])}
    except (OSError, ValueError):
        problems.append(f"Ollama does not answer at {OLLAMA}: start it with  brew services start ollama.")
    else:
        if model not in names and f"{model}:latest" not in names:
            problems.append(f"The model {model} is not installed: run  ollama pull {model}.")
    return problems


def pending_lines(text):
    marker = next((m for m in PENDING if m in text), None)
    if marker is None:
        return []
    start = text.index(marker) + len(marker)
    end = text.find("\n## ", start)
    body = text[start:] if end == -1 else text[start:end]
    return [line for line in body.split("\n") if line.startswith("- [ ] ")]


def unescape(value):
    return re.sub(r"\\(.)", r"\1", value)


def description(root, source, folder):
    if source.startswith("local:jds/"):
        name = source.removeprefix("local:jds/")
        path = root / "jds" / name
        if not name or Path(name).name != name or not path.is_file():
            raise LookupError(f"{source} does not exist")
        text = path.read_text(encoding="utf-8")
        end = text.find("\n---", 4)
        found = FRONT_URL_RE.search(text[4:end]) if text.startswith("---\n") and end != -1 else None
        return path, found.group(1) if found else ""
    if re.fullmatch(r"https?://\S+", source):
        try:
            result = subprocess.run(
                ["node", "fetch-jd.mjs", source], cwd=root, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=60,
            )
        except subprocess.TimeoutExpired:
            result = None
        if result is None or result.returncode or not result.stdout.strip():
            raise LookupError("the description could not be loaded from this link")
        path = folder / "job.md"
        path.write_text(f"URL: {source}\n\n{result.stdout}", encoding="utf-8")
        return path, source
    raise LookupError("the entry is neither a link nor a file in jds/")


def complete(path, line, done):
    with PIPELINE_LOCK:
        lines = path.read_text(encoding="utf-8").split("\n")
        if line not in lines:
            return
        del lines[lines.index(line)]
        head = next((n for n, text in enumerate(lines) if text.startswith(PROCESSED)), None)
        if head is None:
            while lines and not lines[-1].strip():
                lines.pop()
            lines += ["", PROCESSED[0], "", done, ""]
        else:
            end = next((n for n in range(head + 1, len(lines)) if lines[n].startswith("## ")), len(lines))
            while end > head + 1 and not lines[end - 1].strip():
                end -= 1
            lines[end:end] = ["", done] if end == head + 1 else [done]
        write(path, "\n".join(lines))


def last_error(output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("❌")]
    return (errors or lines or ["no answer"])[-1].lstrip("❌ ")


def merge_tracker(root, log):
    tracker = root / "data" / "applications.md"
    if not tracker.exists():
        write(tracker, TRACKER)
    result = subprocess.run(
        ["node", "merge-tracker.mjs"], cwd=root, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        log(f"The tracker could not be updated: {last_error(result.stdout + result.stderr)}")
    else:
        log("Tracker updated: data/applications.md")


def cells_of(line):
    cells = [cell.strip() for cell in line.removeprefix("- [ ] ").split(" | ")]
    return (cells + ["", ""])[:3]


def label(line):
    source, company, title = cells_of(line)
    return f"{unescape(company)} — {unescape(title)}" if title else source


def evaluate_line(root, line, model, context):
    source, company, title = cells_of(line)
    env = {**os.environ, "OLLAMA_NUM_CTX": str(context), "OLLAMA_TIMEOUT_MS": str(EVAL_TIMEOUT * 1000)}
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as folder:
        try:
            path, url = description(root, source, Path(folder))
            command = ["node", "ollama-eval.mjs", "--model", model, "--file", str(path)]
            result = subprocess.run(
                command + (["--posting-url", url] if url else []), cwd=root, env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=EVAL_TIMEOUT + 120,
            )
        except LookupError as exc:
            return {"status": "skipped", "error": str(exc)}
        except subprocess.TimeoutExpired:
            return {"status": "failed", "error": f"no answer within {EVAL_TIMEOUT // 60} minutes"}
    report = REPORT_RE.search(result.stdout)
    if result.returncode or not report:
        return {"status": "failed", "error": last_error(result.stdout + result.stderr)}
    saved = root / report.group(1)
    found = SCORE_RE.search(saved.read_text(encoding="utf-8")) if saved.is_file() else None
    score = found.group(1).replace(",", ".") if found else "?"
    complete(root / "data" / "pipeline.md", line, f"- [x] #{report.group(2)} | {source} | {company} | {title} | {score}/5 | PDF ❌")
    return {"status": "done", "score": score, "report": report.group(1), "minutes": (time.monotonic() - started) / 60}


def evaluate(root, model, context, log=print):
    pipeline = root / "data" / "pipeline.md"
    lines = pending_lines(pipeline.read_text(encoding="utf-8")) if pipeline.exists() else []
    if not lines:
        log("The career-ops inbox has no pending jobs.")
        return 0, 0, 0
    done = failed = skipped = 0
    log(f"Evaluating {len(lines)} job(s) with {model}. Each one takes several minutes.")
    for number, line in enumerate(lines, 1):
        log(f"[{number}/{len(lines)}] {label(line)}")
        result = evaluate_line(root, line, model, context)
        if result["status"] == "done":
            log(f"    {result['score']}/5 in {result['minutes']:.0f} min → {result['report']}")
            done += 1
        elif result["status"] == "skipped":
            log(f"    skipped, stays in the inbox: {result['error']}")
            skipped += 1
        else:
            log(f"    failed: {result['error']}")
            failed += 1
    if done:
        merge_tracker(root, log)
    log(f"{done} evaluated, {failed} failed, {skipped} skipped.")
    return done, failed, skipped


def waiting(root):
    pipeline = root / "data" / "pipeline.md"
    found = {}
    for line in pending_lines(pipeline.read_text(encoding="utf-8")) if pipeline.exists() else []:
        match = LOCAL_JD_RE.fullmatch(cells_of(line)[0])
        if match:
            found.setdefault(match.group(2), line)
    return found


def report_header(path):
    with path.open(encoding="utf-8", errors="replace") as file:
        head = file.read(4000)
    fields = {}
    for key, value in HEADER_RE.findall(head):
        fields.setdefault(key.lower(), value)
    found = SCORE_RE.search(head)
    fields["score"] = found.group(1).replace(",", ".") if found else None
    return fields


def results(root):
    pipeline, reports = root / "data" / "pipeline.md", root / "reports"
    if not pipeline.exists() or not reports.is_dir():
        return {}
    files = {}
    for file in sorted(reports.iterdir()):
        match = REPORT_FILE_RE.fullmatch(file.name)
        if match:
            files.setdefault(int(match.group(1)), file)
    found = {}
    for number, job_id in EVALUATED_RE.findall(pipeline.read_text(encoding="utf-8")):
        file = files.get(int(number))
        if file:
            found[job_id] = {"report": file.name, **report_header(file)}
    return found


def mark_applied(root, job_id, summary, when):
    found = results(root).get(job_id)
    if not found:
        return False
    run = lambda *args: subprocess.run(["node", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    drafted = lambda item: "approved" in item.get("source", "")
    answers = {
        "freeText": [{"question": item["label"], "answer": item["value"]} for item in summary if drafted(item) and not item.get("file")],
        "fieldValues": [{"field": item["label"], "value": item["value"]} for item in summary if not drafted(item) and not item.get("file")],
        "files": [{"field": item["label"], "path": item["value"]} for item in summary if item.get("file")],
    }
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "answers.json"
        path.write_text(json.dumps(answers, ensure_ascii=False), encoding="utf-8")
        run("application-answers.mjs", "--report", str(root / "reports" / found["report"]), "--input", str(path),
            "--state", "submitted", "--date", when)
    number = REPORT_FILE_RE.fullmatch(found["report"]).group(1)
    return run("set-status.mjs", str(int(number)), "Applied", "--on", when).returncode == 0


def report_text(root, job_id):
    found = results(root).get(job_id)
    if not found:
        return None
    text = (root / "reports" / found["report"]).read_text(encoding="utf-8", errors="replace")
    cut = text.find("\n---\n")
    return text[cut + 5:].strip() if cut != -1 else text
