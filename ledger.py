"""DuckDB models the reporting pipeline. Python independently audits the raw rows."""

import csv
from decimal import Decimal
from functools import lru_cache
from io import StringIO
import re

import duckdb

from retrieval import MANIFEST
from snapshot import ROOT, digest

STATE = "congestion_surcharge"
ZONE = "cbd_congestion_fee"
LEGACY = "2023-02-01"
DATES = tuple(day for day in MANIFEST["files"] if day != LEGACY)
PLANS = {
    "drop": ("nys", "0"),
    "merge": ("nys + mta", "0"),
    "separate": ("nys", "mta"),
}


def cents(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"-?\d{1,10}(?:\.\d{1,2})?", raw):
        raise ValueError("Invalid or missing charge. Source needs review.")
    return int(Decimal(raw) * 100)


@lru_cache(maxsize=4)
def parse(raw):
    reader = csv.DictReader(StringIO(raw.decode("utf-8")))
    return list(reader)


def load(day):
    spec = MANIFEST["files"][day]
    raw = (ROOT / f"{day}.csv").read_bytes()
    if digest(raw) != spec["sha256"]:
        raise ValueError("The dataset changed. Revalidate its provenance before use.")
    records = parse(raw)
    if len(records) != spec["rows"] or not records:
        raise ValueError("Incomplete source")
    return records


def source(day, count):
    if day not in DATES or not 1 <= count <= len(load(day)):
        raise ValueError("Invalid sample")
    return [
        (i, cents(r[STATE]), cents(r[ZONE])) for i, r in enumerate(load(day)[:count], 1)
    ]


def totals(rows):
    state = sum(r[1] for r in rows)
    zone = sum(r[2] for r in rows)
    return {"rows": len(rows), "state": state, "zone": zone, "total": state + zone}


def detect(day, count):
    before = list(load(LEGACY)[0])
    after = list(load(day)[0])
    baseline = MANIFEST["sources"][LEGACY[:4]]["fields"]
    current = MANIFEST["sources"][day[:4]]["fields"]
    added = [key for key in current if key not in baseline]
    if (
        set(added) != {ZONE, "request_source"}
        or not set(before) <= baseline.keys() <= current.keys()
        or set(after) != set(before).union(added)
    ):
        raise ValueError("Unexpected contract change. Manual review required.")
    rows = source(day, count)
    return dict(
        legacy=before,
        added=added,
        expected=totals(rows),
        affected=sum(zone != 0 for _, _, zone in rows),
        both=sum(zone != 0 and state != 0 for _, state, zone in rows),
        hash=MANIFEST["files"][day]["sha256"],
    )


def transform(day, count, plan):
    # Keep SQL fixed. No question, model output or uploaded SQL reaches DuckDB.
    left, right = PLANS[plan]
    load(day)
    with duckdb.connect(config={"threads": 1}) as db:
        path = ROOT / f"{day}.csv"
        relation = db.read_csv(str(path), header=True, all_varchar=True)
        relation.create_view("trips")
        return db.execute(
            f"""
            WITH amounts AS (
                SELECT row_number() OVER () AS trip,
                       CAST(CAST(congestion_surcharge AS DECIMAL(14,2))*100 AS BIGINT) AS nys,
                       CAST(CAST(cbd_congestion_fee AS DECIMAL(14,2))*100 AS BIGINT) AS mta
                FROM trips
            )
            SELECT trip,{left} AS state_cents,{right} AS zone_cents
            FROM amounts WHERE trip<=? ORDER BY trip
        """,
            [count],
        ).fetchall()


def audit(expected, actual):
    baseline = totals(expected)
    report = totals(actual)
    rows = {r[0]: r for r in actual}
    keys_ok = len(rows) == len(actual) == len(expected) and set(rows) == {
        r[0] for r in expected
    }
    differences = [
        {
            "row": i,
            "expected": [state, zone],
            "actual": list(rows[i][1:]) if i in rows else None,
        }
        for i, state, zone in expected
        if rows.get(i) != (i, state, zone)
    ]
    checks = {
        "identity": keys_ok,
        "total": baseline["total"] == report["total"],
        "categories": (baseline["state"], baseline["zone"])
        == (report["state"], report["zone"]),
        "per_trip": keys_ok and not differences,
    }
    return {
        "actual": report,
        "delta": report["total"] - baseline["total"],
        "checks": checks,
        "mismatches": len(differences),
        "example": differences[0] if differences else None,
        "passed": all(checks.values()),
    }


def trial(day, count, plan):
    return {"plan": plan, **audit(source(day, count), transform(day, count, plan))}
