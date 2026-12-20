import html
import json
import plistlib
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    PlaywrightError, sync_playwright = Exception, None

import apply_rules as rules
import career_ops

PAGE_SCRIPT = Path(__file__).with_name("apply_page.js").read_text(encoding="utf-8")
MAX_STEPS = 25
CONTEXT = 16384
HEADLESS = False
BUSY = ("starting", "working", "input", "waiting", "review", "check")
ACTIVE = BUSY + ("handover",)
ALLOWED = {
    "answers": ("input",),
    "continue": ("waiting", "handover", "check"),
    "submit": ("review",),
    "confirm": ("check",),
    "cancel": ACTIVE,
}


MAC_BROWSERS = {
    "com.brave.browser": "Brave Browser", "com.google.chrome": "Google Chrome", "com.microsoft.edgemac": "Microsoft Edge",
    "org.chromium.chromium": "Chromium", "com.vivaldi.vivaldi": "Vivaldi", "com.operasoftware.opera": "Opera",
}
WINDOWS_BROWSERS = ("chrome.exe", "brave.exe", "msedge.exe", "vivaldi.exe", "opera.exe", "chromium.exe")
LINUX_BROWSERS = ("google-chrome", "google-chrome-stable", "brave-browser", "microsoft-edge", "chromium", "chromium-browser", "vivaldi")


class Cancelled(Exception):
    pass


def mac_browser():
    path = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
    try:
        handlers = plistlib.loads(path.read_bytes()).get("LSHandlers", [])
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    ident = next((item.get("LSHandlerRoleAll") for item in handlers if item.get("LSHandlerURLScheme") == "https"), None)
    name = MAC_BROWSERS.get((ident or "").lower())
    for folder in (Path("/Applications"), Path.home() / "Applications"):
        program = folder / f"{name}.app" / "Contents" / "MacOS" / str(name)
        if name and program.is_file():
            return name, str(program)
    return None


def windows_browser():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as key:
            progid = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + r"\shell\open\command") as key:
            command = winreg.QueryValueEx(key, "")[0]
    except OSError:
        return None
    found = re.match(r'\s*"([^"]+)"|\s*(\S+)', command)
    program = found and (found.group(1) or found.group(2))
    return (Path(program).stem, program) if program and Path(program).name.lower() in WINDOWS_BROWSERS else None


def linux_browser():
    try:
        desktop = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    name = desktop.removesuffix(".desktop")
    program = shutil.which(name) if name in LINUX_BROWSERS else None
    return (name, program) if program else None


def user_browser():
    find = {"darwin": mac_browser, "win32": windows_browser}.get(sys.platform, linux_browser)
    try:
        return find()
    except Exception:
        return None


def host(url):
    return (urlsplit(url or "").hostname or "").lower()


def notify(text):
    if sys.platform == "darwin":
        try:
            subprocess.Popen(["osascript", "-e", f"display notification {json.dumps(text)} with title \"JobSearch\""],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


def chat(model, system, user, temperature=0.0):
    body = {
        "model": model, "stream": False, "think": False,
        "options": {"temperature": temperature, "num_ctx": CONTEXT},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    request = urllib.request.Request(f"{career_ops.OLLAMA}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=900) as reply:
        return json.load(reply)["message"]["content"].strip()


def problems(root, model):
    found = rules.missing_setup(root) + career_ops.local_problems(root, model)
    if sync_playwright is None or rules.yaml is None:
        found.insert(0, 'The agent needs Playwright and PyYAML: run  pip install "playwright==1.63.0" pyyaml  in the virtual environment.')
    return list(dict.fromkeys(found))


def trim(text, limit):
    text = (text or "").strip()
    if not limit or len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind("\n"))
    return cut[:end + 1].strip() if end > limit // 2 else cut.rstrip()


def slug(text):
    return re.sub(r"[^A-Za-z0-9ÄÖÜäöüß]+", "_", text or "").strip("_")[:40] or "x"


def short(error):
    return str(error).splitlines()[0][:160]


def letter_html(text, facts, job, german, subject=None, place=None):
    candidate = facts["candidate"]
    street = rules.answer(facts, "address_street") or ""
    town = " ".join(part for part in (rules.answer(facts, "address_zip"), facts["location"].get("city") or rules.answer(facts, "city")) if part)
    sender = [candidate.get("full_name"), street, town, candidate.get("phone"), candidate.get("email")]
    when = date.today().strftime("%d.%m.%Y") if german else date.today().strftime("%d %B %Y")
    place = place or facts["location"].get("city") or ""
    subject = subject or (f"Bewerbung als {job.get('title')}" if german else f"Application for {job.get('title')}")
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text.strip()) if part.strip()]
    body = "".join(f"<p>{html.escape(part).replace(chr(10), '<br>')}</p>" for part in paragraphs)
    return f"""<!doctype html><html lang="{'de' if german else 'en'}"><meta charset="utf-8"><style>
@page {{ size: A4; margin: 22mm 22mm 20mm 25mm; }}
body {{ font: 10.5pt/1.5 "Helvetica Neue", Arial, sans-serif; color: #111; }}
.sender {{ font-size: 9pt; color: #444; margin-bottom: 18mm; }}
.recipient {{ margin-bottom: 10mm; }}
.date {{ text-align: right; margin-bottom: 8mm; }}
h1 {{ font-size: 11pt; margin: 0 0 6mm; }}
p {{ margin: 0 0 3.5mm; }}
</style><body>
<div class="sender">{html.escape(" · ".join(part for part in sender if part))}</div>
<div class="recipient">{html.escape(job.get('company') or '')}</div>
<div class="date">{html.escape(", ".join(part for part in (place, when) if part))}</div>
<h1>{html.escape(subject)}</h1>
{body}
</body></html>"""


class Session:
    def __init__(self, job, root, output, model):
        self.job, self.root, self.output, self.model = job, root, output, model
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.inbox = None
        self.state, self.message = "starting", "Opening the browser …"
        self.questions, self.summary, self.log = [], [], []
        self.started = time.time()
        self.facts = None
        self.letter = None
        self.context = self.playwright = None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self):
        self.thread.start()

    def public(self):
        with self.lock:
            return {
                "job_id": self.job["id"], "title": self.job.get("title"), "company": self.job.get("company"),
                "state": self.state, "message": self.message, "questions": self.questions,
                "summary": list(self.summary), "log": self.log[-6:], "model": self.model,
                "elapsed": round(time.time() - self.started),
            }

    def note(self, text):
        with self.lock:
            self.log.append(f"{datetime.now():%H:%M:%S} {text}")
            del self.log[:-40]
        print(f"[apply] {text}", flush=True)

    def set(self, state, message, questions=None, alert=False):
        with self.lock:
            self.state, self.message, self.questions = state, message, questions or []
        self.note(message)
        if alert:
            notify(message)

    def command(self, kind, payload=None):
        with self.lock:
            if self.state not in ALLOWED.get(kind, ()):
                return f"That is not possible right now ({self.state})."
            self.inbox = (kind, payload)
        self.wake.set()
        return None

    def check_cancel(self):
        with self.lock:
            if self.inbox and self.inbox[0] == "cancel":
                raise Cancelled()

    def wait_for(self, *kinds):
        while True:
            self.wake.wait()
            self.wake.clear()
            with self.lock:
                command, self.inbox = self.inbox, None
            if command and command[0] == "cancel":
                raise Cancelled()
            if command and command[0] in kinds:
                return command

    def run(self):
        try:
            self.facts = rules.load_facts(self.root)
            with sync_playwright() as playwright:
                self.playwright = playwright
                self.context = self.launch(playwright)
                try:
                    self.work()
                finally:
                    try:
                        self.context.close()
                    except PlaywrightError:
                        pass
        except Cancelled:
            self.set("cancelled", "Stopped. Nothing was sent.")
        except Exception as exc:
            closed = "closed" in str(exc).lower()
            self.set("cancelled" if closed else "failed",
                     "The browser window was closed. Nothing was sent." if closed else f"The agent stopped: {short(exc)}")

    def launch(self, playwright):
        options = {"headless": HEADLESS, "viewport": None, "accept_downloads": False, "args": ["--no-first-run", "--no-default-browser-check"]}
        found = user_browser()
        if found:
            name, program = found
            try:
                context = playwright.chromium.launch_persistent_context(
                    str(self.output / "browser" / slug(name)), executable_path=program, **options)
                self.note(f"Using {name} with a profile of its own for the agent")
                return context
            except PlaywrightError as exc:
                self.note(f"{name} could not be started ({short(exc)}), using the built-in Chromium instead")
        else:
            self.note("The default browser is not one the agent can drive, using the built-in Chromium")
        return playwright.chromium.launch_persistent_context(str(self.output / "browser" / "chromium"), **options)

    def work(self):
        url = rules.start_url(self.job)
        page = self.context.pages[0] if self.context.pages else self.context.new_page()
        if not url:
            self.handover("This job has no link the agent could open.")
        else:
            self.set("working", f"Opening {host(url)} …")
            self.goto(page, url)
        in_form = submitted = False
        steps, seen, clicked = 0, {}, set()
        while True:
            self.check_cancel()
            steps += 1
            if steps > MAX_STEPS:
                self.handover("The agent took too many steps on this site. Continue in the browser window, or try again.")
                steps = 0
                continue
            page = self.page()
            self.settle(page)
            snap = self.snapshot(page)
            mark = self.signature(snap)
            seen[mark] = seen.get(mark, 0) + 1
            if seen[mark] > 2:
                self.handover("The page did not change after the last step. Continue in the browser window, or try again.")
                seen.clear()
                continue
            if rules.CONFIRMED.search(snap["text"]):
                if submitted:
                    return self.finish(page)
                self.handover("This page looks like a confirmation, but the agent has not sent anything. Please check the browser window.")
                continue
            if self.cookie_banner(page, snap, clicked, in_form):
                continue
            if snap["password"]:
                self.wait_user("Please log in or create an account in the agent's browser window, then click Continue. "
                               "It has a profile of its own, so you log in once per site and stay logged in. The agent never types passwords.")
                seen.clear()
                continue
            kind, fields = rules.page_kind(snap, in_form)
            if kind == "form" and rules.portal(snap["host"]):
                self.handover("The application form runs inside a job board. The agent only applies on the employer's own site, so please apply here yourself.")
                continue
            if kind == "page":
                target = self.start_target(snap)
                if target:
                    self.click(page, target, f"Clicking “{target['text']}” …")
                    continue
                if snap["mailto"]:
                    self.handover(f"This job asks for an application by email to {', '.join(snap['mailto'])}. The agent does not send emails.")
                elif rules.portal(snap["host"]):
                    self.handover("The application on this job board runs inside the portal. The agent only applies on the employer's own site, so please apply here yourself.")
                else:
                    self.handover("No application form and no apply button were found on this page.")
                continue
            in_form = True
            if not self.fill(page, fields):
                continue
            snap = self.snapshot(page)
            empty = [field for field in rules.page_kind(snap, True)[1] if field.get("required") and not field.get("value")]
            if empty:
                names = ", ".join(f"“{field['label'][:50]}”" for field in empty[:5])
                self.wait_user(f"These required fields are still empty: {names}. Please fill them in the browser window, then click Continue.")
                continue
            submit, ahead = self.buttons(snap)
            if ahead:
                self.click(page, ahead, f"Clicking “{ahead['text']}” …")
                continue
            if not submit:
                self.handover("The form has no Next or Send button the agent recognises. Continue in the browser window, or try again.")
                continue
            self.review(snap)
            self.click(page, submit, "Sending the application …")
            submitted = True
            if self.wait_confirmation():
                return self.finish(self.page())
            self.set("check", "The agent clicked Send but saw no confirmation. Look at the browser window: was the application sent?", alert=True)
            if self.wait_for("confirm", "continue")[0] == "confirm":
                return self.finish(self.page())
            submitted = False
            seen.clear()

    def page(self):
        pages = [page for page in self.context.pages if not page.is_closed()]
        page = pages[-1] if pages else self.context.new_page()
        try:
            page.bring_to_front()
        except PlaywrightError:
            pass
        return page

    def goto(self, page, url):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except PlaywrightError as exc:
            self.note(f"Loading {host(url)} was slow or failed: {short(exc)}")

    def settle(self, page):
        for state, limit in (("domcontentloaded", 20000), ("networkidle", 6000)):
            try:
                page.wait_for_load_state(state, timeout=limit)
            except PlaywrightError:
                pass
        page.wait_for_timeout(800)

    def snapshot(self, page):
        snap = {"fields": [], "clicks": [], "text": "", "password": False, "captcha": False, "mailto": [],
                "url": page.url, "host": host(page.url), "title": ""}
        for frame in page.frames:
            try:
                part = frame.evaluate(PAGE_SCRIPT)
            except PlaywrightError:
                continue
            if frame == page.main_frame:
                snap.update(url=part["url"], host=part["host"], title=part["title"])
            snap["fields"] += part["fields"]
            snap["clicks"] += part["clicks"]
            snap["text"] += "\n" + part["text"]
            snap["password"] |= part["password"]
            snap["captcha"] |= part["captcha"]
            snap["mailto"] += [address for address in part["mailto"] if address not in snap["mailto"]]
        return snap

    def signature(self, snap):
        fields = tuple((field["label"], field.get("value") or "") for field in snap["fields"][:40])
        return snap["url"].split("#")[0], fields, tuple(click["text"] for click in snap["clicks"][:30])

    def locate(self, page, ident):
        for frame in page.frames:
            try:
                found = frame.locator(f'[data-js-apply="{ident}"]')
                if found.count():
                    return found.first
            except PlaywrightError:
                continue
        return None

    def click(self, page, target, message):
        self.set("working", message)
        found = self.locate(page, target["id"])
        if found is None:
            return
        try:
            found.scroll_into_view_if_needed(timeout=5000)
        except PlaywrightError:
            pass
        try:
            found.click(timeout=10000)
        except PlaywrightError as exc:
            self.note(f"Click failed: {short(exc)}")
        page.wait_for_timeout(1500)

    def cookie_banner(self, page, snap, clicked, in_form):
        if "cookie" not in snap["text"].casefold():
            return False
        patterns = (rules.COOKIE_REJECT,) if in_form else (rules.COOKIE_REJECT, rules.COOKIE_ACCEPT)
        for pattern in patterns:
            target = next((click for click in snap["clicks"] if click["id"] not in clicked and pattern.search(click["text"])), None)
            if target:
                clicked.add(target["id"])
                self.click(page, target, f"Closing the cookie banner (“{target['text']}”) …")
                return True
        return False

    def start_target(self, snap):
        clicks = snap["clicks"]
        if rules.portal(snap["host"]):
            internal = re.compile(r"easy apply|einfach bewerben|schnellbewerbung|mit indeed bewerben|apply with indeed|indeed apply", re.IGNORECASE)
            return next((click for click in clicks if rules.EXTERNAL_APPLY.search(click["text"])), None) or next(
                (click for click in clicks if rules.APPLY_START.search(click["text"]) and not internal.search(click["text"])), None)
        found = next((click for click in clicks if rules.APPLY_START.search(click["text"])), None)
        return found or self.model_click(snap)

    def model_click(self, snap):
        elements = [{"id": click["id"], "text": click["text"], "href": click["href"][:120]} for click in snap["clicks"][:40]]
        if not elements:
            return None
        self.set("working", f"Asking {self.model} which button starts the application …")
        try:
            data = self.chat_json(rules.CLICK_PROMPT, json.dumps({"PAGE": snap["title"], "ELEMENTS": elements}, ensure_ascii=False))
        except (OSError, ValueError, KeyError) as exc:
            self.note(f"The model could not choose: {short(exc)}")
            return None
        return next((click for click in snap["clicks"] if click["id"] == data.get("id")), None)

    def chat_json(self, system, user):
        self.check_cancel()
        text = chat(self.model, system, user)
        try:
            return rules.extract_json(text)
        except ValueError as exc:
            self.check_cancel()
            return rules.extract_json(chat(self.model, system, f"{user}\n\nYour last answer was not valid JSON ({exc}). Answer with the JSON object only."))

    def buttons(self, snap):
        def button(click):
            href = click["href"]
            return click["submit"] or not href or href.endswith("#") or href.startswith("javascript:")

        def best(pattern):
            found = [click for click in snap["clicks"] if pattern.search(click["text"]) and button(click)
                     and not re.search(r"abbrechen|cancel|zurück|back", click["text"], re.IGNORECASE)]
            found.sort(key=lambda click: not click["submit"])
            return found[0] if found else None
        return best(rules.SUBMIT), best(rules.NEXT)

    def fill(self, page, fields):
        todo = [field for field in fields if not field.get("value")]
        if not todo:
            return True
        self.facts = rules.load_facts(self.root)
        actions, asks, drafts, rest = rules.plan_fields(todo, self.facts, self.job)
        missing = [ask for ask in asks if ask["kind"] == "upload"]
        if missing:
            self.wait_user(f"Put a PDF for “{missing[0]['label'][:60]}” into {self.root / 'documents'}, then click Continue. {missing[0]['note']}")
            return False
        if rest:
            self.set("working", f"Asking {self.model} about {len(rest)} field(s) …")
            accepted, more = self.model_fields(rest)
            actions, asks = actions + accepted, asks + more
        for action in actions:
            self.put(page, action["field"], action["value"], action["source"])
        questions = list(asks)
        covers = [field for kind, field in drafts if kind == "cover"]
        if covers:
            question = self.cover_question(covers[0])
            question["fields"] = [field["id"] for field in covers]
            if any(field["type"] == "file" for field in covers):
                question["note"] = "Becomes a PDF for the upload."
            questions.append(question)
        questions += [self.text_question(field) for kind, field in drafts if kind == "text"]
        if questions:
            self.ask(page, [question for question in questions if question], {field["id"]: field for field in todo})
        return True

    def model_fields(self, fields):
        compact = [{key: field.get(key) for key in ("id", "type", "label", "hint", "required")} | {
            "options": [option["label"] if isinstance(option, dict) else option for option in field.get("options") or []]} for field in fields]
        candidate = {key: value for key, value in self.facts["candidate"].items() if isinstance(value, str)}
        user = json.dumps({"JOB": {"title": self.job.get("title"), "company": self.job.get("company")}, "CANDIDATE": candidate,
                           "CV": self.facts["cv"][:6000], "FIELDS": compact}, ensure_ascii=False)
        try:
            data = self.chat_json(rules.FIELDS_PROMPT, user)
        except (OSError, ValueError, KeyError) as exc:
            self.note(f"The model gave no usable answer: {short(exc)}")
            data = {}
        return rules.check_model_actions(data, fields, self.facts)

    def text_question(self, field):
        limit = field.get("maxlength") or 1500
        self.set("working", f"Drafting an answer to “{field['label'][:60]}” with {self.model} …")
        user = json.dumps({"QUESTION": field["label"], "LIMIT": limit, "JOB": self.job_text(), "CANDIDATE": self.candidate(),
                           "CV": self.facts["cv"][:6000]}, ensure_ascii=False)
        try:
            self.check_cancel()
            draft = trim(chat(self.model, rules.DRAFT_PROMPT, user, 0.4), limit)
        except (OSError, ValueError, KeyError) as exc:
            draft = ""
            self.note(f"No draft: {short(exc)}")
        return rules.question(field, "draft", value=draft, note=f"Draft by {self.model}. Edit it, then approve.")

    def template_letter(self):
        template = self.facts.get("cover_template") or ""
        _, body = rules.template_parts(template)
        numbered, holes = rules.numbered_template(body)
        if not holes:
            return body
        user = json.dumps({"TEMPLATE": numbered, "JOB": self.job_text(), "CANDIDATE": self.candidate(), "CV": self.facts["cv"][:6000]}, ensure_ascii=False)
        try:
            fills = self.chat_json(rules.TEMPLATE_PROMPT, user)
        except (OSError, ValueError, KeyError) as exc:
            self.note(f"The template could not be filled: {short(exc)}")
            return ""
        fills = {str(key).lstrip("#"): value for key, value in fills.items() if isinstance(value, str)}
        if sum(str(number) in fills for number in range(1, len(holes) + 1)) < 0.7 * len(holes):
            self.note("The model left most of the template empty, so it writes a free draft instead")
            return ""
        return rules.fill_template(body, fills)

    def cover_question(self, field):
        if self.letter is None and self.facts.get("cover_template"):
            self.set("working", f"Filling your cover letter template with {self.model} …")
            self.check_cancel()
            self.letter = self.template_letter() or None
        if self.letter is None:
            self.set("working", f"Drafting a cover letter with {self.model} …")
            german = rules.language(self.job.get("description") or self.job.get("title")) == "German"
            template = self.facts.get("cover_template") or ""
            user = json.dumps({"LANGUAGE": "German" if german else "English", "JOB": self.job_text(), "CANDIDATE": self.candidate(),
                               "CV": self.facts["cv"][:6000], **({"TEMPLATE": template[:4000]} if template else {})}, ensure_ascii=False)
            try:
                self.check_cancel()
                self.letter = trim(chat(self.model, rules.COVER_PROMPT, user, 0.4), 3000)
            except (OSError, ValueError, KeyError) as exc:
                self.letter = ""
                self.note(f"No cover letter draft: {short(exc)}")
        question = rules.question(field, "cover", value=self.letter,
                                  note="Becomes a PDF for the upload." if field["type"] == "file" else f"Draft by {self.model}. Edit it, then approve.")
        question["type"] = "textarea"
        return question

    def job_text(self):
        return {"title": self.job.get("title"), "company": self.job.get("company"), "location": self.job.get("location"),
                "description": (self.job.get("description") or "")[:6000]}

    def candidate(self):
        keep = ("full_name", "location", "linkedin", "portfolio_url")
        return {key: self.facts["candidate"].get(key) for key in keep if self.facts["candidate"].get(key)}

    def ask(self, page, questions, by_id):
        for number, question in enumerate(questions, 1):
            question["id"] = f"q{number}"
        count = len(questions)
        self.set("input", f"{count} {'question needs' if count == 1 else 'questions need'} your answer.", questions, alert=True)
        _, answers = self.wait_for("answers")
        given = {item.get("id"): item for item in answers if isinstance(item, dict)} if isinstance(answers, list) else {}
        self.set("working", "Filling in your answers …")
        for question in questions:
            item = given.get(question["id"])
            if item is None:
                continue
            value = str(item.get("value") or "").strip()
            if question["kind"] == "cover":
                self.letter = value
                self.use_letter(page, question, value, by_id)
                continue
            if question["type"] == "checkbox":
                value = rules.fit({"type": "checkbox"}, value)
            if item.get("remember") and question["kind"] == "ask" and (value or question["type"] == "checkbox"):
                rules.remember(self.root, question["key"], value or "false")
            source = "you" if question["kind"] == "ask" else "draft, approved"
            for ident in question["fields"]:
                field = by_id.get(ident)
                fitted = rules.fit(field, value) if field and value else ""
                if field and (fitted or field["type"] == "checkbox"):
                    self.put(page, field, trim(fitted, field.get("maxlength")), source)

    def use_letter(self, page, question, text, by_id):
        if not text:
            return
        for ident in question["fields"]:
            field = by_id.get(ident)
            if field is None:
                continue
            if field["type"] == "file":
                self.put(page, field, str(self.letter_pdf(text)), "cover letter, approved")
            else:
                self.put(page, field, trim(text, field.get("maxlength")), "cover letter, approved")

    def letter_pdf(self, text):
        german = rules.language(text) == "German"
        name = self.facts["candidate"].get("full_name") or "Bewerbung"
        path = self.root / "output" / f"{'Anschreiben' if german else 'Cover_letter'}_{slug(name)}_{slug(self.job.get('company'))}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        browser = self.playwright.chromium.launch()
        try:
            page = browser.new_page()
            head, _ = rules.template_parts(self.facts.get("cover_template") or "")
            subject, place = rules.template_header(head, self.job) if head else (None, None)
            page.set_content(letter_html(text, self.facts, self.job, german, subject, place))
            page.pdf(path=str(path), format="A4", print_background=True)
        finally:
            browser.close()
        return path

    def put(self, page, field, value, source):
        found = self.locate(page, field["id"])
        label = field.get("label") or "(no label)"
        if found is None:
            self.note(f"Field “{label[:50]}” disappeared")
            return
        kind = field["type"]
        try:
            if kind == "file":
                found.set_input_files(value)
            elif kind == "select":
                found.select_option(label=value, timeout=5000)
            elif kind == "radio":
                option = next((option for option in field.get("options") or [] if option["label"] == value), None)
                if option is None:
                    raise PlaywrightError(f"no option {value}")
                self.set_checked(page, option["id"], True)
            elif kind == "checkbox":
                self.set_checked(page, field["id"], bool(value))
            else:
                found.fill(value, timeout=5000)
                if field.get("combobox"):
                    found.press("ArrowDown")
                    found.press("Enter")
                elif found.input_value() != value:
                    found.fill("")
                    found.press_sequentially(value, delay=15)
        except PlaywrightError as exc:
            self.note(f"Could not fill “{label[:50]}”: {short(exc)}")
            return
        shown = Path(value).name if kind == "file" else ("yes" if value else "no") if kind == "checkbox" else value
        with self.lock:
            self.summary.append({"label": label, "value": shown, "source": source, "file": kind == "file"})

    def set_checked(self, page, ident, on):
        found = self.locate(page, ident)
        try:
            found.set_checked(on, timeout=3000)
        except PlaywrightError:
            found.evaluate("(el, on) => { if (el.checked !== on) el.click(); }", on)

    def wait_user(self, message):
        self.set("waiting", message, alert=True)
        self.wait_for("continue")
        self.set("working", "Continuing …")

    def handover(self, message):
        self.set("handover", message, alert=True)
        self.wait_for("continue")
        self.set("working", "Trying again …")

    def review(self, snap):
        message = "Everything is filled in. Check the summary, then send the application."
        if snap["captcha"]:
            message += " The page shows a captcha: solve it in the browser window first."
        self.set("review", message, alert=True)
        self.wait_for("submit")

    def wait_confirmation(self):
        for _ in range(10):
            time.sleep(2.5)
            page = self.page()
            if rules.CONFIRMED.search(self.snapshot(page)["text"]):
                return True
        return False

    def finish(self, page):
        folder = self.output / "applications"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            page.screenshot(path=str(folder / f"{self.job['id']}.png"))
        except PlaywrightError:
            pass
        with self.lock:
            summary = list(self.summary)
        today = date.today().isoformat()
        record = {"job": self.job, "url": page.url, "submitted": datetime.now().isoformat(timespec="seconds"), "summary": summary, "tracker": False}
        record["tracker"] = career_ops.mark_applied(self.root, self.job["id"], summary, today)
        career_ops.write(folder / f"{self.job['id']}.json", json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        tracker = " The career-ops tracker now says Applied." if record["tracker"] else " The career-ops tracker follows once the job is evaluated."
        self.set("submitted", "The application was sent." + tracker)


def after_evaluation(root, output, job_id):
    path = output / "applications" / f"{job_id}.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if record.get("tracker"):
        return
    if career_ops.mark_applied(root, job_id, record.get("summary") or [], record.get("submitted", "")[:10] or date.today().isoformat()):
        record["tracker"] = True
        career_ops.write(path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
