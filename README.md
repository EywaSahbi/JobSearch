# JobSearch

Scrapes job boards and companies' own career sites for your search terms around the places you pick on a map, lists the results on a page in your browser, and can pass jobs to [career-ops](https://github.com/career-ops-hq/career-ops), which scores them against your CV.

Everything runs on your machine. No account is needed.

This file is the only documentation of the project, including the bundled `app/career-ops/` folder. The code has no comments.

## How it works

1. **Choose:** In the viewer, “Search settings” sets the places (pins with a radius on a map), the search terms, the title filter and the sources.
2. **Collect:** `app/scraper.py` queries the job boards for every search term and place, then the career sites of the companies it has come across, and replaces the previous results with what it finds.
3. **Review:** `app/viewer.html` lists the jobs with filters, a search box and keyboard shortcuts.
4. **Evaluate:** One click sends a job and its description to the career-ops inbox. A local model on your machine scores it against your CV right away, and the viewer shows the score and the report. An AI command-line tool can evaluate the inbox as well.

## Getting started

Requires Python 3.10 or newer and JobSpy 1.4.1 or a later 1.x version; older JobSpy versions do not work with this code. Once, in the project folder:

```
python3 -m venv .venv
source .venv/bin/activate
pip install "python-jobspy>=1.4.1,<2"
python jobsearch.py
```

On Windows the second line is `.venv\Scripts\activate`. The virtual environment in `.venv/` keeps JobSpy apart from the system's Python; macOS with Homebrew, for example, refuses `pip install` outside one. In a new terminal, activate it again before `python jobsearch.py`, or run `.venv/bin/python jobsearch.py` directly. The commands in this file assume an activated environment.

The viewer opens at `http://127.0.0.1:8765`. Before the first run, open “Search settings” and add at least one place and one search term. After that the “Scrape now” button starts a run; `Ctrl+C` in the terminal stops the server.

| Command | Effect |
|---|---|
| `python jobsearch.py` | start the viewer |
| `python jobsearch.py --scrape` | scrape in the terminal only, without the viewer |
| `--hours 24` | only jobs posted in the last 24 hours |
| `--fast` | do not load job descriptions after the search |
| `--sites indeed linkedin` | query only these sources instead of those chosen in the search settings, see [Sources](#sources) for the names |
| `--csv` | with `--scrape`: also write `app/output/jobs.csv` |
| `--no-open` | do not open the browser |
| `python jobsearch.py --evaluate` | evaluate the jobs in the career-ops inbox with a local model, see [Evaluating with a local model](#evaluating-with-a-local-model) |
| `--model qwen3:8b` | with `--evaluate`: use this Ollama model instead of `LOCAL_MODEL` |

## Project layout

The top level holds only this README, `jobsearch.py` to start the program and `.gitignore`. Everything else is in `app/`.

| Path | Content |
|---|---|
| `jobsearch.py` | starts the program |
| `app/scraper.py` | scraper and local server |
| `app/viewer.html` | viewer, a single file without a build step |
| `app/settings.js` | the “Search settings” window |
| `app/config.py` | loads, checks and saves the search settings |
| `app/places.py` | place lookup with OpenStreetMap and the distance check |
| `app/sources.py` | sources that do not go through JobSpy |
| `app/companies.py` | company career sites: recognizing them, remembering them and reading their jobs |
| `app/career_ops.py` | sends jobs to career-ops and has a local model evaluate them |
| `app/vendor/leaflet/` | the map library, see [Third-party code](#third-party-code) |
| `app/settings.json` | your search settings, written on the first save, not in Git |
| `app/output/jobs.json` | all collected jobs, not in Git |
| `app/output/jobs.js` | the same data as a script for the viewer, not in Git |
| `app/output/places.json` | places already looked up, not in Git |
| `app/output/companies.json` | company career sites found so far, not in Git |
| `app/career-ops/` | career-ops, see [Third-party code](#third-party-code) |

## Your data stays on your machine

The repository contains only the program. Everything you set up or collect is excluded from Git, so a fresh clone starts without anybody's search, jobs or CV:

| What | Where |
|---|---|
| your search: places, search terms, title filter, sources, company career pages | `app/settings.json` |
| scraped jobs, looked-up places and company career sites found | `app/output/` |
| your CV, profile and documents for career-ops | `app/career-ops/cv.md`, `app/career-ops/config/profile.yml`, `app/career-ops/modes/_profile.md`, `app/career-ops/portals.yml`, `app/career-ops/documents/` |
| career-ops inbox, reports, job descriptions and generated CVs | `app/career-ops/data/`, `app/career-ops/reports/`, `app/career-ops/jds/`, `app/career-ops/output/` |

Saved, applied and hidden marks live in your browser and never reach the repository either.

## Search settings

The “Search settings” button in the viewer opens a window with a world map. What you set there is saved in `app/settings.json` next to `app/scraper.py`, and `python jobsearch.py --scrape` uses the same file. Without the file no search is set up: there are no places, no search terms and no title filter, and all sources are chosen. Until a place and a search term are saved, “Scrape now” only shows a reminder.

| Setting | Meaning |
|---|---|
| Locations | places to search from, each with its own radius of 5 to 200 km |
| Search terms | job titles or keywords, one per line; every term is searched at every place |
| Title filter | words that drop a job by its title, and words that keep it anyway |
| Sources | job boards to query, and “Company career sites”, see [Company career sites](#company-career-sites) |
| Company career pages | optional links to career pages of companies you want included, one per line |

- **Pins:** A click on the map sets a pin on the nearest town, because the job boards search by place name, not by coordinates. A dragged pin moves to the nearest town where it is dropped. The slider under each place sets its radius, and the circle on the map follows.
- **City search:** The search box lists up to five matching towns, for example the Cambridge in England and the one in the USA. It searches when you press Enter, not while you type, because OpenStreetMap allows one lookup per second.
- **Place names:** The job boards get the name in the place's own language, for example “München” rather than “Munich”.
- **Searches per run:** The window counts the searches a run makes: search terms times places times the sources that cover each place. Company career sites are read once per run, not per term and place, and are named separately.
- **Saving:** “Save” applies from the next run, “Save and scrape” starts one right away. While a run is going, saving is blocked. Settings without a place, a search term or a source are not saved; the window says why.
- **Broken file:** If `app/settings.json` cannot be read, the terminal says so and no search is set up until you save again.
- **Command line:** `--sites` replaces the chosen sources for that run. A viewer started with `--sites` uses it for every run it starts.

### Other settings

The remaining settings are constants at the top of `app/scraper.py`.

| Name | Meaning |
|---|---|
| `RESULTS_PER_SEARCH` | results per search term, place and source |
| `HOURS_OLD` | maximum age of a posting, in hours |
| `MAX_DETAILS` | maximum number of descriptions loaded per source and run |
| `PORT` | port of the local server |
| `CAREER_OPS_DIR` | folder that contains career-ops |
| `LOCAL_MODEL` | Ollama model for `--evaluate` |
| `LOCAL_CONTEXT` | context window of that model for `--evaluate`, in tokens |

### Title filter

- Matching ignores case.
- Without an asterisk only the whole word counts: `Lead` does not match “Leadership”.
- With an asterisk part of a word counts too: `*trainee*` matches “Traineeship” and “Graduate-Trainee”.
- The words that keep a job win. With `Junior` among them, “(Junior/Senior) Developer” is kept even though `Senior` is excluded.
- Every word needs a letter or digit; a lone `*` would drop every job.
- The filter also applies to stored jobs: when the viewer starts and when the settings are saved, jobs that no longer pass it are removed. Saved and applied jobs stay visible anyway, see [The viewer](#the-viewer).

### Place lookup

- **Service:** Places are looked up with Nominatim, the free search service of OpenStreetMap. No account is needed. All lookups go through the local server, which names the program and waits at least a second between two lookups, as Nominatim's usage policy requires.
- **Remembered places:** Every answer, including “not found”, is stored in `app/output/places.json` and not asked again.
- **Failing lookups:** A failed lookup is not stored and is tried again next time. If Nominatim refuses requests or three lookups in a row fail, the run asks no more for its remaining searches; jobs whose town is unknown are kept.

## The scraper

- **One job, one entry:** Same title, same company and same city count as the same job, whichever board it came from. This is also how the job ID is built. The links of all boards are collected in that entry. Titles in other scripts, such as Japanese or Cyrillic, get IDs of their own and do not merge.
- **City:** The city of a job is the first part of its location. A location that only names a country, such as “Netherlands”, or only the state of North Rhine-Westphalia counts as no city.
- **Failing source:** If a query fails, the run continues. The error is printed in the terminal.
- **Loading descriptions:** LinkedIn, the Arbeitsagentur, StepStone, Absolventa and some company career sites (SmartRecruiters, JOIN, Softgarden) return no description in their search results. The scraper loads it afterwards, one job at a time, at most twice per job and at most `MAX_DETAILS` jobs per source and run. If a job is listed on several sources, the Arbeitsagentur, StepStone and Absolventa are asked first and LinkedIn last. A posting date found on the job page fills in a missing one.
- **Blocking source:** After five failed requests in a row the scraper leaves that source alone for the rest of the run. The remaining jobs follow on the next run.
- **JobSpy dependency:** Loading LinkedIn descriptions uses an internal JobSpy function, which may change with a library update. If it does, LinkedIn is skipped when loading descriptions and everything else keeps working.
- **Checkpoints:** The data is saved once after the search and again after loading descriptions, so an interrupted run loses no results.
- **Every run replaces the stored jobs:** After a run, `app/output/jobs.json` holds only the jobs that run found. A job found again keeps its description, so it is not loaded twice, and the time it was first found, so “New in last run” still shows only new jobs. Its links and search terms come from the current run.
- **Jobs that stay:** Jobs sent to career-ops stay even when a run no longer finds them. If a source fails during a run, for example because there is no connection or LinkedIn blocks, its jobs from the previous run stay as well, so a run without internet deletes nothing. The same holds for each company career site on its own. A run that is interrupted before the search has finished leaves the stored jobs unchanged.
- **Saved, applied and hidden jobs:** Saved and applied jobs stay visible through the copy the viewer keeps, see [The viewer](#the-viewer). Hidden jobs disappear once no run finds them; if one is found again, it is still hidden.

### Sources

| Name | Website | Countries | Access | Radius | Description |
|---|---|---|---|---|---|
| `indeed` | indeed.com, the site of the place's country | about 60 | JobSpy | the place's radius | in the search results |
| `linkedin` | linkedin.com | all | JobSpy | the place's radius | loaded afterwards |
| `glassdoor` | glassdoor.com, the site of the place's country | about 20 | JobSpy | the place's radius | in the search results |
| `arbeitsagentur` | arbeitsagentur.de | Germany | job search API | the place's radius | loaded afterwards |
| `stepstone` | stepstone.de | Germany | result page | fixed by StepStone, then checked by distance | loaded afterwards |
| `absolventa` | absolventa.de | Germany | result pages | fixed by Absolventa, then checked by distance | loaded afterwards |
| `companies` | the companies' own career sites | all | public job feeds of the companies' applicant tracking systems | checked by distance | mostly in the feed, otherwise loaded afterwards |

- **JobSpy:** Indeed, LinkedIn and Glassdoor are queried through the JobSpy library. Indeed and Glassdoor have one site per country; the scraper uses the site of the place's country and skips the source where JobSpy knows no site. LinkedIn gets the place with its country, for example “Amsterdam, Netherlands”. JobSpy works in miles, so the radius is converted.
- **Germany only:** The Arbeitsagentur (the German Federal Employment Agency), StepStone and Absolventa only list jobs in Germany and are only asked for places in Germany. The settings window shows for each place which of the chosen sources are skipped there.
- **Arbeitsagentur:** The search uses the API behind the job search on arbeitsagentur.de. It is not officially documented and may change. Apprenticeships are excluded.
- **StepStone:** There is no API. The scraper reads the first result page per search term and place, so at most 25 jobs, and only requests addresses without query parameters, as StepStone's `robots.txt` allows. If StepStone changes its page layout, the source returns nothing until `app/sources.py` is updated. Salaries estimated by StepStone are ignored; only salaries stated by the employer are kept.
- **Absolventa:** A job board for graduates and entry-level jobs. There is no API. The scraper reads the result pages per search term and place, 20 jobs per page, and moves on to the next page only while a page is full and `RESULTS_PER_SEARCH` is not reached. Absolventa sorts by distance and shows no posting date in its results, so `--hours` and `HOURS_OLD` do not apply to it; the date is taken from the job page when its description is loaded. A trailing “...” that some advertisers add to their titles is removed.
- **Distance check:** StepStone and Absolventa search with their own fixed radius. The scraper therefore looks up the town of each of their results, see [Place lookup](#place-lookup), and drops jobs farther from the pin than its radius. A job that names several towns is kept when one of them is inside. Jobs whose town cannot be found are kept.
- **Not included:** Google Jobs currently returns no data through JobSpy, XING requires a login, and Arbeitnow and service.bund.de offer no search and returned very few relevant jobs. Berufsstart.de was tested in October 2026: across all search terms it listed at most 33 jobs nationwide.

### Company career sites

Many jobs are posted on a company's own career site first, and some never reach a job board, so fewer people apply. There is no free database of all career sites, so the scraper builds its own list in `app/output/companies.json`:

1. **Finding companies:** Indeed often names the page where a job is really posted. If that page belongs to one of the systems below, the company is added to the list. Every run can add more.
2. **Your own companies:** Links in “Company career pages” in the search settings are read as well. A link to a company website works if the page links to one of the systems below.
3. **Reading the jobs:** With “Company career sites” chosen, each run reads all open jobs of every company on the list, six companies at a time.
4. **Filtering:** A job is kept when its title contains one of your search terms and one of its places lies within the radius of one of your pins. The search terms are matched loosely: case, spaces and hyphens do not matter, so `Softwareentwickler` matches “Software-Entwickler (m/w/d)” and `Solution engineer` matches “Solutions Engineer”. The title filter applies as usual. A fully remote job is kept when the system states its country and that is the country of a pin.

| System | How it is read |
|---|---|
| Personio | XML feed |
| SmartRecruiters | public API, only jobs in the countries of your pins |
| Workday | public API, searched with each search term, at most 100 results per term |
| Recruitee | public API |
| Teamtailor | RSS feed |
| Greenhouse | public API |
| Lever | public API |
| JOIN | public API, including the salary where the company shows it |
| Softgarden | job list page |

- **Same job, one entry:** A job found on a board and on the career site is one entry with both links, because the company keeps the name it had on the board. The “Company site” source in the viewer shows these jobs; a job whose only link is “Company site” is on no board the run searched.
- **Posting age:** Career sites list only open jobs, so `--hours` and `HOURS_OLD` do not apply. The posting date is kept where the system states one.
- **Forgetting companies:** A company found on a board is dropped from the list when no board has linked to it and none of its jobs has matched for 60 days, or when its career site could not be read in three runs in a row. It comes back when a board links to it again. Your own links stay until you remove them.
- **Custom domains:** Recruitee and Teamtailor career sites often run under the company's own domain. The scraper recognizes them from the shape of the link and asks the site once to confirm; addresses that turn out to be something else are not asked again for 30 days. At most 20 such checks are made per run.
- **Not included:** SAP SuccessFactors career sites have no feed and their job pages carry no structured data. The Arbeitsagentur links mostly point to other job boards, not to companies.
- **Settings:** The limits are constants at the top of `app/companies.py`: `WORKERS` (companies read at the same time), `FORGET_DAYS`, `MAX_FAILURES`, `MAX_PROBES` and the page limits.

## The local server

| Route | Effect |
|---|---|
| `GET /` | viewer |
| `GET /output/jobs.js` | data for the viewer |
| `GET /api/status` | progress of the running scrape |
| `POST /api/scrape` | start a run |
| `GET /api/career-ops` | whether career-ops was found, which jobs were sent, their evaluations and the state of the local evaluation |
| `POST /api/career-ops` | send jobs to career-ops and queue them for the local evaluation |
| `POST /api/career-ops/evaluate` | queue sent jobs that are still waiting in the inbox |
| `GET /api/career-ops/report?id=…` | the evaluation report of a job |
| `GET /api/settings` | the search settings, the sources and the countries each source covers |
| `POST /api/settings` | check and save the search settings |
| `GET /api/places?q=…` | towns matching a name |
| `GET /api/places/nearest?lat=…&lon=…` | the town nearest to a point on the map |
| `GET /settings.js`, `GET /vendor/leaflet/…` | the settings window and the map library |

- **Local only:** The server listens on `127.0.0.1` and only accepts requests from its own page. Other websites cannot reach it.
- **One server per port:** If an instance is already running, a second start only opens the browser. On Windows a second server could otherwise bind the same port.
- **Progress bar:** The search and the loading of descriptions each take half of the bar. With `--fast` it belongs to the search alone.

## The viewer

- Views: Open, New in last run, Saved, Applied, Hidden
- Filters by city, search term, source, posting date and remote
- Search in title, company and description
- Sorting by date, company, title or career-ops score
- The career-ops evaluation of each sent job, see [Evaluation in the viewer](#evaluation-in-the-viewer)
- Light or dark colors, depending on the system setting

| Key | Effect |
|---|---|
| `↑` `↓` or `K` `J` | browse |
| `O` | open the posting |
| `S` | save |
| `B` | mark as applied |
| `X` | hide |
| `C` | send to career-ops |
| `/` | search |

- **Data:** The viewer loads `app/output/jobs.js` as a script, so `app/viewer.html` also works when opened as a file. The “Search settings”, “Scrape now” and “Send to career-ops” buttons need the running server, though.
- **Map:** The map images come from the OpenStreetMap tile servers and need an internet connection. They are shown with muted colors, and inverted in dark mode. The keyboard shortcuts are off while the settings window is open.
- **Your marks:** Saved, applied, hidden and read are stored in the browser's localStorage, so they apply to that browser only.
- **Jobs no longer found:** Saved and applied jobs keep a copy in the browser, so they stay visible after a run no longer finds them. Every job the last run did not find carries a “No longer listed” tag; the posting has probably been taken down. If storage runs full, the copies are kept without descriptions.
- **Next job:** When a job leaves the list because you hid it or applied, the next one is selected.
- **Reload:** After “Show results” the viewer returns to the job you had open.
- **Descriptions:** Descriptions arrive as Markdown from the job boards. The viewer escapes the whole text first and then builds only a fixed set of formatting. HTML inside a posting is therefore shown as text and never executed.

## Sending jobs to career-ops

career-ops scores a job against your CV, writes an adapted CV and keeps track of your applications. Its own scanner does not search Indeed, LinkedIn or Glassdoor.

The “Send to career-ops” button (or “Send all to career-ops” in the Saved view) creates two things per job:

- a file `app/career-ops/jds/<company>-<title>-<id>.md` with the job's details, its links and the full description
- a line at the end of the “Pending” section of `app/career-ops/data/pipeline.md` that points to this file

```
- [ ] local:jds/<file> | Company | Title | Location | posted: 2026-10-06
```

career-ops then reads the description locally and does not have to fetch the posting itself.

- **Already sent:** The job ID is part of the file name, which is how the server knows what is already in career-ops. A job is sent only once and carries a “career-ops” tag in the list. Deleting its file in `jds/` makes it sendable again.
- **Content comes from the viewer:** The viewer sends the job itself, not just its ID, so saved jobs can be sent even after the scraper has removed them.
- **Input checks:** The server only accepts entries with a valid ID and a title. All fields are collapsed to one line, and links must start with `http` or `https`.
- **Inbox line:** A `|` in a title or company name would split the line into the wrong columns and is replaced with `/`. Square brackets are escaped. This matches what career-ops does when it writes the inbox itself.
- **Section names:** The inbox section may be called “Pending” (English), “Pendientes” (Spanish) or “Offen” (German). If the file is missing it is created with career-ops' skeleton; if only the section is missing it is added before “Processed”.
- **File names:** German umlauts and ß are transliterated and names are shortened, because Windows paths end at 260 characters.
- **Job without description:** The file then holds the details and links and notes that no description was loaded.
- **No half-written files:** Each file is written next to its target and then moved into place. If writing the inbox fails, the files just created are deleted again; otherwise a job would count as sent without being in the inbox.
- **Missing folder:** If there is no career-ops in `CAREER_OPS_DIR`, nothing is sent and the viewer shows a notice.

### Evaluation in the viewer

When local evaluation is set up, see [Evaluating with a local model](#evaluating-with-a-local-model), the server evaluates every job sent from the viewer right away, one after the other, and the viewer shows the result.

| Tag in the list | Meaning |
|---|---|
| `Queued` | waits for the jobs ahead of it |
| `Evaluating …` | the model is writing the report |
| `3.8/5` | the career-ops score, green from 4.0, below which career-ops advises against applying |
| `Evaluation failed` | the evaluation did not finish; the job stays in the inbox |
| `career-ops` | sent, but not evaluated |

- **Detail view:** Above the description a box shows the score, the archetype, the legitimacy rating, the date and the model. “Full report” opens the whole report from `reports/`. A failed job shows the error and “Try again”; a job not evaluated yet shows “Evaluate now”, or why local evaluation is not set up.
- **Progress:** While a job is evaluated, a button next to “Search settings” shows for how long and how many jobs are queued; a click selects the job being evaluated. Until the queue is empty, the viewer asks the server for news every 4 seconds.
- **Order:** “Best score first” in the sort menu puts the evaluated jobs at the top.
- **Server stopped:** The queue lives in the server, and `Ctrl+C` in its terminal also stops a running evaluation. Jobs sent but not evaluated stay in the inbox, and the next start of the viewer evaluates them.
- **Other evaluations:** The score is read from the inbox and the report, so an evaluation by an AI command-line tool shows up as well if it moves the job to “Processed” in career-ops' format `- [x] #<report> | local:jds/<file> | …`.
- **Without local evaluation:** If Ollama is not running, the model is not installed, or `cv.md` or `config/profile.yml` is missing, jobs are only sent, and the note after sending names what is missing.

## Using career-ops

career-ops has no user interface of its own. You open Claude Code (or a similar AI command-line tool) in the `app/career-ops/` folder, and it follows the instructions and runs the scripts there. It never submits an application; it prepares it, and you send it yourself. The inbox can also be evaluated by a model running on your own machine, see [Evaluating with a local model](#evaluating-with-a-local-model).

### Setup

Once, with Node.js 22.13 or newer:

```
cd app/career-ops
npm install
npm run doctor
```

`npm install` also downloads Chromium, which is needed to create PDFs. `npm run doctor` lists what is still missing.

Your own files that career-ops expects:

| File | Content | Template |
|---|---|---|
| `cv.md` | your CV in Markdown | `examples/cv-example.md` |
| `config/profile.yml` | name, contact details, target roles, salary range | `config/profile.example.yml` |
| `modes/_profile.md` | your priorities for the evaluation | `modes/_profile.template.md` |
| `portals.yml` | companies and searches for the built-in scanner | `templates/portals.example.yml` |

Put existing documents such as your CV as a PDF into `documents/cv/`. `/career-ops intake` reads them and proposes the content for `cv.md`, the profile and `modes/_profile.md`; nothing is written without your confirmation. The `documents/` folder is excluded from Git.

On first start the AI CLI asks for any missing information and creates the files. All paths are relative to `app/career-ops/`.

### Commands

In Claude Code, in the `app/career-ops/` folder:

| Command | Effect |
|---|---|
| `/career-ops pipeline` | evaluate everything in the inbox, including jobs sent from JobSearch |
| `/career-ops` followed by a link or job text | evaluate a single job and create a report and a CV |
| `/career-ops oferta` | evaluate only, without a CV |
| `/career-ops ofertas` | compare several jobs |
| `/career-ops pdf` | create a PDF of the CV adapted to a job |
| `/career-ops cover` | draft a cover letter |
| `/career-ops apply` | help fill in an application form |
| `/career-ops tracker` | show and update the application tracker |
| `/career-ops followup` | list and draft due follow-ups |
| `/career-ops deep` | research a company |
| `/career-ops interview-prep` | prepare for an interview |
| `/career-ops scan` | run the built-in scanner over the companies in `portals.yml` |

`/career-ops` on its own shows the full menu. A plain sentence works as well, for example “Evaluate the jobs in the pipeline”.

### Evaluating with a local model

A language model on your own machine can evaluate the jobs in the inbox. No AI command-line tool and no account are needed, and your CV and the jobs never leave the machine. The viewer does this by itself for every job it sends, see [Evaluation in the viewer](#evaluation-in-the-viewer); `python jobsearch.py --evaluate` evaluates every job in the inbox in the terminal, links included.

Once, besides the setup above (`npm install`, `cv.md`, `config/profile.yml`):

```
brew install ollama
brew services start ollama
ollama pull qwen3.5:9b
```

`qwen3.5:9b` needs Ollama 0.22 or newer; `brew upgrade ollama` updates an older one.

A run takes the jobs in the “Pending” section of `app/career-ops/data/pipeline.md` one after the other:

1. **Description:** For a job sent from JobSearch it is the file in `jds/`. For a link it is loaded from the public interface of Greenhouse, Lever, Ashby or Workday with career-ops' `fetch-jd.mjs`.
2. **Evaluation:** career-ops' own evaluator `ollama-eval.mjs` gives the model the same instructions an AI command-line tool follows (`modes/_shared.md`, `modes/oferta.md`) together with your CV and profile. It writes the report to `reports/` and a tracker row to `batch/tracker-additions/`.
3. **Inbox:** The job moves from “Pending” to “Processed” as `- [x] #<report> | <entry> | <company> | <title> | <score>/5 | PDF ❌`.

At the end, career-ops' `merge-tracker.mjs` adds the new rows to `data/applications.md`, which is created first if it is missing.

- **Model:** `LOCAL_MODEL` in `app/scraper.py`, `qwen3.5:9b` by default; `--model` picks another one for a single run in the terminal, the viewer always uses `LOCAL_MODEL`. On a Mac mini M4 with 24 GB it takes 7.7 GB including the 64k-token context window and runs entirely on the graphics processor. In tests on that machine `qwen3.5:27b` needed 23 GB with only a 16k context, ran partly on the CPU and wrote about 4 tokens per second, while `qwen3:4b` was fast but its evaluations were unreliable.
- **Context window:** `LOCAL_CONTEXT` has to hold the instructions, your CV and profile, the description and the report. The instructions alone are about 35,000 tokens, most of it `modes/oferta.md`.
- **Duration:** On the Mac mini M4 the first job of a run took 9 minutes, because the model reads all the instructions first. Every further job took about 5 minutes, because Ollama keeps the part of the input that stays the same. Ollama unloads the model after 5 idle minutes, so the next run starts slowly again.
- **One at a time:** Do not run `--evaluate` while the viewer is evaluating; both would take the same jobs.
- **Stopping:** `Ctrl+C` ends the run; jobs not evaluated yet stay in “Pending”. A job whose evaluation fails, for example because the model did not answer within 30 minutes (`EVAL_TIMEOUT` in `app/career_ops.py`), stays there as well and is tried again on the next run.
- **Skipped entries:** Links whose description cannot be loaded this way, for example LinkedIn postings, stay in “Pending” for `/career-ops pipeline` in an AI command-line tool, which can open them in a browser.
- **Limits:** The model has no web search and no browser. It estimates the salary (block D) from what it learned and checks the legitimacy of a posting (block G) from its text only. The evaluator always uses the English instructions in `modes/`, also when `language.modes_dir` points elsewhere; the language of the report follows `language.output` in `config/profile.yml`. No adapted CV or PDF is created; for that and for the other commands you still need an AI command-line tool.
- **Recognizing these reports:** The report header says `**Tool:** Ollama (<model>)`, and the tracker note names the model too.

### Postings in other languages

career-ops ships instructions for several job markets under `modes/<language>/`, for example `modes/de/` for German-language postings, which know terms such as probation period, notice period and collective agreements. Activate them per session with a sentence like:

> From now on use the modes in `modes/de/`.

### Results

| Path | Content |
|---|---|
| `data/pipeline.md` | inbox: pending and processed jobs |
| `jds/` | stored job descriptions, including those from JobSearch |
| `reports/` | evaluation reports, one per job, scored from 1 to 5 |
| `app/output/` | generated CVs and cover letters |
| `data/applications.md` | application tracker |

These files, your CV and your profile are excluded by career-ops' `.gitignore`. They stay on your machine and never end up in the repository.

### Updating

The built-in career-ops updater only works in its own Git checkout and refuses to run in this folder. To update, clone the original again and replace the folder, keeping your own files from the two tables above.

## Tests

The project has no automated tests. The career-ops test suite is not included in this repository either.

## Third-party code

- The `app/career-ops/` folder contains the open-source project [career-ops](https://github.com/career-ops-hq/career-ops) by Santiago Fernández de Valderrama, version 1.36.0, under the MIT license, see `app/career-ops/LICENSE`. Its documentation, images, tests and comments have been removed; the code itself is unchanged. The license files are kept.
- Job boards are queried with the [JobSpy](https://pypi.org/project/python-jobspy/) library (MIT license).
- The map uses [Leaflet](https://leafletjs.com) 1.9.4 (BSD 2-Clause license), stored unchanged in `app/vendor/leaflet/` together with its license.
- Map images and place data come from [OpenStreetMap](https://www.openstreetmap.org/copyright) (© OpenStreetMap contributors, Open Database License); the map shows this credit. Places are looked up with OpenStreetMap's Nominatim service under its usage policy.

The scraper, the viewer, the search settings and the career-ops integration are this project's own code.
