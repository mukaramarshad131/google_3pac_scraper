# Root causes & optimizations (July 2026)

## Root causes of slow / inaccurate runs

| # | Root cause | Impact | Fix applied |
|---|---|---|---|
| 1 | **Wrong search queries** — NSW sheet `Locality` is suburb-only (`Sydney`, `Haymarket`). App searched bare suburb names → wrong Local Packs (or none). | Accuracy | `KEYWORD_SUFFIX` + `utils/query_builder.build_search_query()` → `Sydney Family Lawyer` |
| 2 | **Batch cooldown 5–20s** every ~15–35 keywords | ~0.3–1s amortized/kw | `BATCH_COOLDOWN_*=0` skips pauses entirely |
| 3 | **Browser recycle every N batches** (Chrome relaunch + warmup) | 3–8s per recycle | `BATCH_RECYCLE_BROWSER=false`, `BATCH_RECYCLE_EVERY_N=0`; recycle only after CAPTCHA |
| 4 | **`REQUEST_DELAY` 0.65–1.8s** between keywords | Idle wait | Default **0.25s** with light jitter |
| 5 | **Long post-nav settle waits** (180–350ms + 1.8–6s selectors) | Dead time | 80–160ms settle; 1.2–4.5s selector budgets |
| 6 | **Parser used global `a[data-cid]`** | False business names / Yes | Pack-scoped extraction only |
| 7 | **No → empty Business Names** | Spec mismatch | Validator writes **`N/A`**; failures too |
| 8 | **Playwright greenlet cross-thread** (historical) | Crashes / restarts | Inline browser worker on pipeline thread |
| 9 | **Full HTML CAPTCHA dumps** (historical) | 0.2–1s/kw | URL + short `innerText` probe |

**Steady-state target (CAPTCHA-free):** ~2–4s/keyword → ~900–1800 kw/hour (network-bound).

## What changed in this pass

### Accuracy
1. **Query builder** — producer appends `KEYWORD_SUFFIX` (default `Family Lawyer`) unless already present.
2. **Local Pack Yes** — requires ≥1 cleaned business name from pack-scoped DOM.
3. **Local Pack No** — `Business Count = 0`, `Business Names = N/A` (completed + failed rows).
4. **Parser** — no longer scrapes orphan `a[data-cid]` outside pack roots (Knowledge Panel FPs).
5. **Geo** — `uule` + Stanmore geolocation retained for AU Local Pack bias.

### Speed
1. **No batch cooldown** when `BATCH_COOLDOWN_MAX_SECONDS=0`.
2. **No periodic browser recycle** (CAPTCHA-only recycle).
3. **Shorter request delay** (0.25s) and settle waits.
4. **MAX_RETRIES=0** for happy path; `FINAL_RETRY_PASS` still re-queues failures once.
5. **Excel flush** every 10 rows / 5s — frequent enough for large files without thrashing saves.

### Reliability (unchanged architecture)
- Sequential one-by-one Google searches (`WORKER_COUNT=1`)
- Producer → job queue → worker → result queue → Excel writer
- Streaming keyword reads + slim checkpoints for large workbooks
- Failed keywords logged and written; process continues

## If CAPTCHA rises, dial back

```
REQUEST_DELAY_SECONDS=0.8
BATCH_COOLDOWN_MIN_SECONDS=5
BATCH_COOLDOWN_MAX_SECONDS=10
BATCH_RECYCLE_EVERY_N=3
HUMAN_LIKE_SEARCH=true
```

## After deploying

1. Restart Flask (`.\.venv\Scripts\python.exe app.py` or `run.bat`).
2. Cancel any stuck job; re-upload / start so queries use the new suffix.
3. Confirm logs show searches like `Sydney Family Lawyer`, not bare `Sydney`.
