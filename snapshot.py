"""Fetch data and field definitions from NYC Open Data. Never run on app startup."""

import csv
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent / "data"
BASE = "https://data.cityofnewyork.us"
DATASETS = {"2023": "4b4i-vvec", "2025": "irx2-vgm4"}
FIELDS = [
    "vendorid",
    "payment_type",
    "fare_amount",
    "tip_amount",
    "tolls_amount",
    "total_amount",
    "congestion_surcharge",
    "airport_fee",
]


def digest(raw):
    return sha256(raw).hexdigest()


def fetch():
    files = {}
    sources = {}
    for year, identifier in DATASETS.items():
        metadata = f"{BASE}/api/views/{identifier}.json"
        meta = httpx.get(metadata, timeout=30).raise_for_status().json()
        fields = {
            col["fieldName"]: col.get("description", "") for col in meta["columns"]
        }
        sources[year] = {"url": metadata, "name": meta["name"], "fields": fields}
        baseline = sources["2023"]["fields"]
        if not baseline.keys() <= fields.keys() or not set(FIELDS) <= baseline.keys():
            raise ValueError("Missing baseline field; review the dictionary")
        columns = FIELDS + [name for name in fields if name not in baseline]
        if set(columns) - set(FIELDS) - {"cbd_congestion_fee", "request_source"}:
            raise ValueError("Review new fields before including them in a snapshot")
        for month in ["02"] if year == "2023" else ["02", "04", "09"]:
            date = f"{year}-{month}-01"
            params = {
                "$select": ",".join(columns),
                "$limit": "1000",
                "$order": "tpep_pickup_datetime,:id",
                "$where": f"tpep_pickup_datetime between '{date}T00:00:00' and '{date}T23:59:59' and payment_type in ('1','2','3','4')",
            }
            res = httpx.get(
                f"{BASE}/resource/{identifier}.csv", params=params, timeout=90
            ).raise_for_status()
            rows = csv.DictReader(io.StringIO(res.text))
            if rows.fieldnames != columns or len(list(rows)) != 1000:
                raise ValueError(f"Unexpected NYC sample for {date}")
            files[date] = {
                "url": str(res.request.url),
                "sha256": digest(res.content),
                "rows": 1000,
            }
            (ROOT / f"{date}.csv").write_bytes(res.content)
            print(date, files[date]["sha256"])
    manifest = {
        "captured_utc": datetime.now(timezone.utc).isoformat(),
        "sources": sources,
        "files": files,
    }
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    fetch()
