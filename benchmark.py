"""Release-gate ablation and end-to-end recovery timings; no provider calls."""

from datetime import datetime, timezone
import json
from tempfile import TemporaryDirectory
from time import perf_counter

from incident import Service
from ledger import DATES


def advance(service, state, action):
    return service.advance(state["key"], state["revision"], action)


def benchmark():
    rows = []
    latency = []
    with TemporaryDirectory() as tmp:
        service = Service(tmp + "/bench.db")
        try:
            for date in DATES:
                for count in (100, 250, 500, 1000):
                    start = perf_counter()
                    state = service.start(date, count, False)
                    for plan in ("drop", "merge", "separate"):
                        state = advance(service, state, plan)
                        result = state["history"][-1]
                        checks = result["checks"]
                        expected = plan == "separate"
                        rows.append(
                            dict(
                                date=date,
                                count=count,
                                plan=plan,
                                expected=expected,
                                row_gate=checks["identity"],
                                total_gate=checks["identity"] and checks["total"],
                                full_gate=result["passed"],
                                delta_cents=result["delta"],
                                mismatches=result["mismatches"],
                            )
                        )
                        if result["passed"] != expected:
                            raise RuntimeError("Decision regression")
                    state = advance(service, state, "approve")
                    if len(service.report(state["key"])) != count:
                        raise RuntimeError("Invalid export")
                    latency.append(round((perf_counter() - start) * 1000, 1))
        finally:
            service.close()
    bad = [r for r in rows if not r["expected"]]
    return dict(
        utc=datetime.now(timezone.utc).isoformat(),
        trials=len(rows),
        bad=len(bad),
        unsafe_accepts={
            key: sum(r[key] for r in bad)
            for key in ("row_gate", "total_gate", "full_gate")
        },
        offline_recovery_ms=latency,
        rows=rows,
    )


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
