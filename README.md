# Google Local Pack Analyzer

Production-ready Flask application that analyzes Google search results for **Local Pack** (Map Pack / Local 3-Pack) presence across large keyword workbooks.

Upload an `.xlsx` file → process every keyword with Playwright → write results back to Excel → download the completed workbook. Designed for 10 to 100,000+ keywords with live progress, pause/resume/cancel, incremental saves, and crash-safe checkpoints.

---

## Features

- Drag-and-drop Excel upload with keyword column auto-detection
- API-first local search providers with Playwright browser fallback
- Dedicated Local Pack parser (maintainable selector layer)
- OpenPyXL engine that preserves worksheets/formatting and appends result columns
- Queue with Pending / Running / Completed / Failed / Skipped / Retrying states
- Pause, resume, cancel
- Checkpointing every N rows (workbook + queue + stats)
- Real-time progress dashboard (speed, ETA, failures, retries, live logs)
- Layered architecture with dependency injection
- Rotating application, processing, performance, error, retry, checkpoint, and browser logs

---

## Architecture

```
Presentation (Flask routes + Jinja templates + static JS/CSS)
        ↓
Application (queue orchestration / job lifecycle)
        ↓
Services (Excel, Playwright, Parser, Progress, Checkpoint, Logging)
        ↓
Infrastructure (filesystem folders, Playwright browser, OpenPyXL)
        ↓
Utilities (constants, helpers, validators)
```

| Layer | Responsibility |
|---|---|
| `routes/` | HTTP endpoints only — no business logic |
| `services/queue_service.py` | Job orchestration, pause/resume/cancel |
| `services/excel_service.py` | Workbook I/O and incremental writes |
| `services/playwright_service.py` | Browser lifecycle and navigation |
| `services/browser_engine.py` | Optional JS-rendering browser engines for fallback workflows |
| `services/parser_service.py` | Local Pack detection from SERP DOM/HTML |
| `services/checkpoint_service.py` | Crash-safe resume snapshots |
| `services/progress_service.py` | Live statistics for the UI |
| `config.py` | All tunables via environment variables |

---

## Project structure

```
project/
├── app.py
├── config.py
├── requirements.txt
├── README.md
├── .env.example
├── uploads/
├── output/
├── logs/
├── checkpoints/
├── services/
│   ├── excel_service.py
│   ├── playwright_service.py
│   ├── parser_service.py
│   ├── progress_service.py
│   ├── queue_service.py
│   ├── checkpoint_service.py
│   ├── logging_service.py
│   └── container.py
├── routes/
│   ├── upload_routes.py
│   ├── processing_routes.py
│   ├── download_routes.py
│   └── api_routes.py
├── templates/
│   ├── base.html
│   ├── index.html
│   ├── progress.html
│   └── results.html
├── static/
│   ├── css/style.css
│   └── js/main.js, progress.js
└── utils/
    ├── constants.py
    ├── helpers.py
    └── validators.py
```

---

## Requirements

- Python **3.12+**
- Windows, macOS, or Linux
- Network access to Google Search
- Chromium browser binaries for Playwright

---

## Installation guide

### 1. Clone / open the project

```bash
cd Google_localpack_analyzer
```

### 2. Create and activate a virtual environment

**Windows (PowerShell)**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install Python dependencies

```bash
pip install -r requirements.txt
```

### 4. Install Playwright browser binaries

```bash
playwright install chromium
```

### 5. Configure environment

```bash
copy .env.example .env
```

Edit `.env` and set at least:

```env
SECRET_KEY=your-long-random-secret
```

Optional tunables are documented in `.env.example` and `config.py`.

---

## Running Flask

Development:

```bash
python app.py
```

Then open [http://127.0.0.1:5000](http://127.0.0.1:5000).

Production-style (example with Gunicorn on Linux/macOS):

```bash
gunicorn -w 1 -b 0.0.0.0:5000 --threads 8 "app:create_app()"
```

> Use a **single process** (`-w 1`) because job state and Playwright browsers live in memory. Scale with `WORKER_COUNT` inside the app, not multiple Gunicorn workers.

---

## Running Playwright

Playwright is started automatically by the processing worker.

- `PLAYWRIGHT_HEADLESS=true` (default) runs without a visible window
- Set `PLAYWRIGHT_HEADLESS=false` to watch the browser while debugging
- Timeouts: `PLAYWRIGHT_TIMEOUT_MS`, `PLAYWRIGHT_NAVIGATION_TIMEOUT_MS`
- Politeness delay between searches: `REQUEST_DELAY_SECONDS`
- Retries: `MAX_RETRIES`, `RETRY_DELAY_SECONDS`

If Chromium is missing:

```bash
playwright install chromium
playwright install-deps   # Linux only, when system libs are missing
```

### Browser rendering fallback

For non-Google pages that require JavaScript rendering, `services/browser_engine.py`
provides a small browser-only interface with Playwright by default and optional
Selenium support. It keeps cookies in a persistent browser profile and exposes
normal page-loading timeouts without fingerprint spoofing or CAPTCHA bypassing.

```powershell
python examples/browser_engine_example.py --engine playwright
```

Selenium is optional and not installed by default:

```powershell
pip install selenium
python examples/browser_engine_example.py --engine selenium
```

---

## Usage workflow

1. Open the dashboard and upload an `.xlsx` workbook.
2. Confirm the worksheet and keyword column (auto-detected when possible).
3. Click **Start Processing**.
4. Watch the progress dashboard (current keyword, %, ETA, logs).
5. Pause / resume / cancel as needed.
6. Download the completed workbook from Progress or Results.

### Result columns appended

| Column | Description |
|---|---|
| Local Pack Found | `Yes` / `No` |
| Business Count | Number of businesses detected in the pack |
| Status | Completed / Failed / Skipped |
| Error | Error message when failed |
| Processed Time | UTC timestamp |

---

## API endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/` | Upload dashboard |
| POST | `/upload` | Upload workbook |
| POST | `/upload/preview` | Refresh sheet/column preview |
| POST | `/process/start` | Start processing |
| POST | `/process/pause` | Pause |
| POST | `/process/resume` | Resume / restore checkpoint |
| POST | `/process/cancel` | Cancel |
| GET | `/progress` | Progress UI |
| GET | `/results` | Results UI |
| GET | `/download` | Download current output |
| GET | `/download/<job_id>` | Download by job id |
| GET | `/api/health` | Health check |
| GET | `/api/progress` | JSON progress |
| GET | `/api/logs` | Recent logs |
| GET | `/api/checkpoints` | List checkpoints |
| GET | `/api/config` | Public config |

---

## Configuration

All settings load from environment variables / `.env` via `config.py`.

| Variable | Default | Purpose |
|---|---|---|
| `WORKER_COUNT` | `1` | Parallel Playwright workers (each owns a browser) |
| `CHECKPOINT_INTERVAL` | `25` | Save workbook + checkpoint every N rows |
| `SCRAPE_PROVIDER` | `auto` | Uses SerpAPI or Places API when keys exist, otherwise Playwright |
| `MAX_RETRIES` | `2` | Retries per keyword after transient failures |
| `REQUEST_DELAY_SECONDS` | `20.0` | Free browser-mode delay between searches |
| `CAPTCHA_BACKOFF_SECONDS` | `1800.0` | Free browser-mode wait before retrying after Google block pages |
| `CAPTCHA_STOP_AFTER_STREAK` | `2` | Pauses the job after repeated CAPTCHA pages so it can resume later |
| `GOOGLE_UULE_LOCATIONS` | empty | Optional `|`-separated Google location biases rotated per keyword |
| `PLAYWRIGHT_HEADLESS` | `true` | Headless Chromium |
| `LOG_LEVEL` | `INFO` | Logging verbosity |
| `MAX_CONTENT_LENGTH` | `200MB` | Upload size limit |

---

## Checkpoint / resume

Every `CHECKPOINT_INTERVAL` processed rows the app:

1. Saves the output workbook
2. Writes queue state + completed rows + statistics to `checkpoints/<job_id>.json`

If the process stops unexpectedly:

1. Open the dashboard
2. Use **Resume** on the listed checkpoint, or `POST /process/resume` with `job_id`

Processing continues from the first incomplete keyword row.

---

## Performance notes

- Prefer `WORKER_COUNT=1` for Google rate-limit friendliness; raise carefully.
- Fully free browser mode is intentionally slow. With the default 20s search delay plus 5-15 minute pauses every 8-12 keywords, 5,000 keywords can take multiple days.
- There is no free, unlimited, CAPTCHA-free Google Local Pack endpoint. The app retries, backs off, clears challenged browser storage, and resumes from checkpoints instead of bypassing CAPTCHA.
- If Google shows repeated CAPTCHA pages, the job pauses after `CAPTCHA_STOP_AFTER_STREAK` hits. Wait a few hours, then resume from the checkpoint.
- Workbook is opened once and saved incrementally — avoids full rewrites every row.
- Already-completed checkpoint rows are skipped.
- Empty keyword cells are skipped without browser navigation.
- Large files (100k+) are supported; expect long runtimes dominated by network/SERP latency.

---

## Logging

Logs are written under `logs/`:

- `application.log`
- `processing.log`
- `performance.log`
- `errors.log`
- `retry.log`
- `checkpoint.log`
- `browser.log`

Every entry includes a timestamp. The progress UI also streams an in-memory ring buffer via `/api/logs`.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `playwright not found` / browser missing | Run `playwright install chromium` |
| Upload rejected | Use `.xlsx` only (not `.xls`/CSV); check size limit |
| Keyword column not detected | Select the column manually on the dashboard |
| Navigation timeouts | Increase `PLAYWRIGHT_NAVIGATION_TIMEOUT_MS`; check network / VPN |
| Google consent / captcha pages | Prefer `SCRAPE_PROVIDER=auto` with `SERPAPI_KEY` or `GOOGLE_PLACES_API_KEY`; browser mode backs off, clears challenged storage, and retries |
| Job not resuming | Confirm `checkpoints/*.json` and `output/*.xlsx` still exist |
| UI frozen perception | Processing is backgrounded — open `/progress` and watch `/api/progress` |
| Multiple Gunicorn workers break state | Run a single process; scale with `WORKER_COUNT` |

---

## Development notes

- PEP 8, type hints, and docstrings throughout
- Business logic stays out of Flask routes
- Local Pack selectors live only in `utils/constants.py` + `services/parser_service.py` so DOM changes are isolated
- Do not commit `.env`, uploaded workbooks, or generated outputs

---

## License

Proprietary / internal use unless otherwise specified by the project owner.
