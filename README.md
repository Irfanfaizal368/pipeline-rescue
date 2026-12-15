# Pipeline Rescue

**Can a financial report have the right row count and the right total, but still be wrong?** In 1,000 New York taxi trips, a plausible schema migration leaves the total at **$2,892.50** and assigns charges to the wrong category on **870 trips**.

**Python · FastAPI · LangChain · LangGraph · DuckDB · SQLite**

[Watch the 52-second recording](evidence/demo.mp4) · [Run offline](#run-locally) · [Architecture](#architecture) · [Repair results](evidence/repairs.json) · [Retrieval errors](evidence/retrieval.json)

**Where AI helps:** a schema check detects the new field. Retrieval explains what it means using NYC’s definitions. Only a human can approve a mapping, and an independent calculation can still block the export.

Across 36 controlled trials, checking row counts and totals alone would have accepted **12 of 24 bad repairs**. Checking the fee split for every trip accepted **none**. The trials reuse overlapping samples, not independent outages.

![The report passes row and total checks but fails the fee split and per-trip comparison](evidence/blocked.png)

## The incident

NYC's [2023 Yellow Taxi dictionary](https://data.cityofnewyork.us/d/4b4i-vvec) documents `congestion_surcharge` for New York State. The [2025 dictionary](https://data.cityofnewyork.us/d/irx2-vgm4) keeps that field and adds `cbd_congestion_fee` for the MTA Congestion Relief Zone, effective January 5, 2025. It also adds `request_source` for e-hail origin. This is a **real schema change and a controlled reproduction** of a reporting failure, not a claim that NYC lost money.

The old report expects eight selected fields. The console compares the two dictionaries and snapshot headers, stops on drift and asks an operator to test a mapping. February 1, 2025, first 1,000 qualifying trips:

| DuckDB plan | NYS | MTA | Total | Mismatched trips | Can approve? |
|---|---:|---:|---:|---:|---|
| Ignore new fee | $2,262.50 | $0 | $2,262.50 | 870 | No |
| Combine into NYS | $2,892.50 | $0 | $2,892.50 | 870 | No |
| Keep separate | $2,262.50 | $630.00 | $2,892.50 | 0 | Yes |

These are net congestion charges, including reversals. They are **not** total fares or an amount to add to `total_amount`.

## Run locally

Python 3.10 tested. No cloud account, build step or database server required.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app:factory --factory --host 127.0.0.1 --port 8155
```

Open [the console](http://127.0.0.1:8155/) or [interactive API docs](http://127.0.0.1:8155/docs).

1. Select **2025-02-01**, 1,000 trips, then **Investigate drift**. Inspect the two definitions.
2. Try **Drop new fee**, then **Merge fees**. Notice which checks change.
3. Select **Keep separate**. Refresh the tab or restart the server with the same database. Approval is still pending.
4. Choose **Approve report** and download the CSV. Try a different date or sample size via **New incident**.

By default, LangChain retrieves exact excerpts locally. For generated answers, inject `GROQ_API_KEY` into the **server process only** via your secret manager before startup. The browser selects live mode by default when configured; uncheck it for offline retrieval. Live requests send the question and public definitions to Groq, not trip rows. Do not enter private information. A provider error falls back to excerpts; missing evidence or invalid citations produce an abstention.

## Architecture

```mermaid
flowchart TD
  A[NYC Open Data: Socrata CSV and metadata] -->|offline snapshot| B[Versioned fields and hashed CSVs]
  B --> C[FastAPI: check schema and profile charges]
  C --> D[LangChain: BM25 over one dictionary edition]
  D --> E[Excerpts or Groq structured answer with citations]
  E --> F{LangGraph interrupt: operator decision}
  F -->|test mapping| G[DuckDB: fixed SQL plan]
  B --> H[Python: Decimal reference ledger]
  G --> I[Reconcile row IDs, total, categories and trip values]
  H --> I
  I -->|failed: try another plan| F
  I -->|passed| J{Interrupt: approve report?}
  F -->|reject| K[Closed without export]
  J -->|reject| K
  J -->|approve| L[Recheck and authorize CSV]
```

- **Why RAG?** A header diff identifies additions, not their meaning. [LangChain](retrieval.py) ranks the small official dictionary using BM25 over names and descriptions, boosting exact identifiers. It sends up to four excerpts to Groq GPT-OSS 120B. For this incident both charge citations must be present and retrieved. These checks verify references, not every claim in the prose. No generated text selects SQL or authorizes release.
- **Why LangGraph?** [The graph](incident.py) persists the evidence, plan history and two human decision points in SQLite (`RESCUE_DB`, default `incidents.db`). Each decision must match the current checkpoint ID and available choices. A stale tab gets HTTP 409. Reload after a lost reply; a failed mid-step requires a new incident. The browser remembers the latest incident ID, not the approvals.
- **Why two implementations?** [DuckDB](ledger.py) transforms the source with fixed expressions. Python reads the raw CSV independently and compares signed integer cents, not floating-point sums. It rejects invalid amounts, duplicate or missing IDs, category errors and swapped per-trip values. IDs are positions within one hash-verified file, not cross-snapshot trip identifiers. Approval and each download rerun reconciliation.

### API example

```bash
curl -s http://127.0.0.1:8155/api/incidents \
  -H 'Content-Type: application/json' \
  -d '{"day":"2025-02-01","count":1000,"live":false}'
```

Use the returned `key` and `revision` to POST `{"revision":"…","action":"merge"}` to `/api/incidents/{key}/decisions`. Use the new revision for each subsequent decision. GET `/api/incidents/{key}` to restore state. GET `/api/incidents/{key}/report.csv` returns 409 until approval. POST `/api/ask` with `{"question":"Which fee applies to airport pickups?"}` for read-only retrieval.

## What improved, and what didn't?

**Financial controls.** [Benchmark](benchmark.py): three dates × four overlapping prefixes (100, 250, 500 and 1,000 rows) × three plans. Each prefix contains a nonzero zone fee. The two bad plans are deliberately constructed, not independent production incidents.

| Release rule | Unsafe plans accepted / 24 | Correct plans accepted / 12 |
|---|---:|---:|
| Row identity | 24 | 12 |
| Row identity + combined total | 12 | 12 |
| All four checks | 0 | 12 |

Median **225.2 ms** across 12 local offline runs from incident creation through both failures, correction, scripted approval and report retrieval. Excludes human wait, HTTP, CSV serialization and model latency. Not a production recovery-time estimate.

**Field attribution.** [20 hand-labeled questions](evidence/questions.json): 16 answerable and four unsupported. [Scoring](evaluate.py) compares the first field returned (first citation for RAG) or abstention to the label. Unavailable predictions get no credit. This measures field selection, not prose quality or general diagnosis accuracy.

| Method | Right field / 16 | Correct abstentions / 4 | Overall |
|---|---:|---:|---:|
| Field-name token overlap | 7 | 1 | 8/20 |
| BM25 top result with exact-name boost | 15 | 0 | 15/20 |
| Same retrieval + Groq | 14 | 4 | 18/20 |

**Trade-off:** generation improved rejection of unsupported questions but missed two answerable ones (MTA zone and airport pickup). BM25 alone found both. The baselines rank fields rather than explicitly checking support. These are small author-written cases from one dictionary, not a blind production benchmark.

### Reproduce

```bash
python -m unittest discover -s tests -v
python benchmark.py                 # offline; exits on a decision regression
python evaluate.py                  # optional: live Groq requests, quota applies
```

CI also checks Ruff and JavaScript syntax. Model output and timings may vary. [Frozen inputs and provenance](data/manifest.json) include official definitions, exact queries, row counts and SHA-256 digests. Each CSV contains the first 1,000 pickups ordered by pickup time and Socrata ID for the given date, restricted to payment types 1–4. The samples skew toward early hours; don't extrapolate to citywide revenue.

To fetch again, run `python snapshot.py` in a **separate checkout**; this overwrites snapshots and metadata. Review upstream differences before replacing evidence. The application does not fetch live trips at startup.

**Operating limits:** This is a private single-worker demonstration for one known schema change. It has no login, reviewer identity, access controls, quota enforcement or multi-process locking. Don't expose it directly to the internet. A shared deployment would require authenticated approval, durable storage, transactional version checks, rate limits and retention controls.
