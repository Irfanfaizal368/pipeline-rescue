import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx

from app import create
from benchmark import advance
from evaluate import score
import incident
import ledger
import retrieval

DATE = ledger.DATES[0]


class Money(TestCase):
    def test_signed_cents(self):
        self.assertEqual(ledger.cents("-0.75"), -75)
        self.assertEqual(ledger.cents("2.5"), 250)
        self.assertEqual(ledger.cents("0"), 0)

    def test_missing_or_fractional_cents_never_silently_rounded(self):
        for value in [None, "", "1.005", "N/A", "NaN", "1e6", " -0.75", "2."]:
            with self.assertRaises(ValueError):
                ledger.cents(value)

    def test_schema(self):
        profile = ledger.detect(DATE, 1000)
        self.assertEqual(profile["added"], [ledger.ZONE, "request_source"])
        self.assertEqual(
            profile["expected"], dict(rows=1000, state=226250, zone=63000, total=289250)
        )
        self.assertEqual(profile["both"], 868)

    def test_file_integrity(self):
        ledger.load(DATE)
        with patch.object(Path, "read_bytes", return_value=b"changed"):
            with self.assertRaises(ValueError):
                ledger.load(DATE)

    def test_unprojected_metadata_change_requires_review(self):
        fields = ledger.MANIFEST["sources"]["2025"]["fields"]
        with patch.dict(fields, unexpected_fee="Additional charge"):
            with self.assertRaises(ValueError):
                ledger.detect(DATE, 10)

    def test_expected_fee_deltas(self):
        for day, loss in zip(ledger.DATES, [63000, 49275, 53175]):
            trial = ledger.trial(day, 1000, "drop")
            self.assertTrue(trial["checks"]["identity"])
            self.assertEqual(trial["delta"], -loss)
            self.assertFalse(trial["passed"])

    def test_total_only_is_not_enough(self):
        trial = ledger.trial(DATE, 1000, "merge")
        self.assertEqual(trial["delta"], 0)
        self.assertTrue(trial["checks"]["total"])
        self.assertFalse(trial["checks"]["categories"])
        self.assertEqual(trial["mismatches"], 870)

    def test_swapped_amounts_pass_category_totals_only(self):
        result = ledger.audit([(1, 250, 0), (2, 0, 75)], [(1, 0, 75), (2, 250, 0)])
        self.assertTrue(result["checks"]["categories"])
        self.assertFalse(result["passed"])

    def test_duplicate_row_id(self):
        result = ledger.audit([(1, 0, 0), (2, 0, 0)], [(1, 0, 0), (1, 0, 0)])
        self.assertFalse(result["checks"]["identity"])
        self.assertFalse(result["passed"])

    def test_dynamic_sample(self):
        for day in ledger.DATES:
            for n in (10, 87, 997):
                result = ledger.trial(day, n, "separate")
                self.assertTrue(result["passed"])
                self.assertEqual(result["actual"]["rows"], n)


class Evidence(TestCase):
    def test_edition_filter(self):
        self.assertNotIn(
            ledger.ZONE, [d.metadata["field"] for d in retrieval.corpus("2023")]
        )
        self.assertEqual(retrieval.lookup(ledger.ZONE)[0]["field"], ledger.ZONE)

    def test_source_text_is_exact(self):
        for doc in retrieval.lookup("congestion fees and tax"):
            self.assertEqual(
                doc["quote"],
                retrieval.MANIFEST["sources"]["2025"]["fields"][doc["field"]],
            )

    def test_no_evidence(self):
        self.assertFalse(retrieval.lookup("xyzabcdef"))
        self.assertEqual(retrieval.answer("xyzabcdef", [], True)["mode"], "abstained")

    def test_missing_required_source(self):
        docs = retrieval.lookup("airport_fee")
        self.assertEqual(
            retrieval.answer("airport_fee", docs, required=["2023:fare_amount"])[
                "mode"
            ],
            "abstained",
        )

    @patch.dict(os.environ, GROQ_API_KEY="unused")
    @patch("retrieval.generate")
    def test_invented_identifier(self, gen):
        gen.return_value = retrieval.Finding(
            supported=True, answer="Unsupported.", citations=["2025:not_a_field"]
        )
        result = retrieval.answer("fare_amount", retrieval.lookup("fare_amount"), True)
        self.assertEqual(result["mode"], "abstained")
        self.assertNotIn("Unsupported", result["text"])

    @patch.dict(os.environ, GROQ_API_KEY="unused")
    @patch("retrieval.generate", side_effect=TimeoutError("private failure"))
    def test_timeout_does_not_expose_provider_exception(self, _):
        result = retrieval.answer("fare_amount", retrieval.lookup("fare_amount"), True)
        self.assertEqual(result["mode"], "fallback")
        self.assertNotIn("private failure", str(result))
        self.assertTrue(result["sources"])

    def test_published_scores(self):
        results = json.loads(Path("evidence/retrieval.json").read_text())
        questions = json.loads(Path("evidence/questions.json").read_text())
        self.assertEqual(
            [[r["question"], r["expected"]] for r in results["rows"]], questions
        )
        self.assertEqual(score(results["rows"]), results["scores"])

    @patch.dict(os.environ, GROQ_API_KEY="unused")
    @patch("retrieval.generate")
    def test_partial_evidence_and_malformed_output(self, gen):
        docs = retrieval.lookup("congestion_surcharge cbd_congestion_fee")
        required = ["2025:" + field for field in (ledger.STATE, ledger.ZONE)]
        gen.return_value = retrieval.Finding(
            supported=True, answer="Partial", citations=required[:1]
        )
        self.assertEqual(
            retrieval.answer("compare", docs, True, required)["mode"], "abstained"
        )
        gen.return_value = None
        self.assertEqual(
            retrieval.answer("compare", docs, True, required)["mode"], "fallback"
        )


class Workflow(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "checkpoint.db"
        self.service = incident.Service(self.path)
        self.addCleanup(lambda: self.service.close())
        self.state = self.service.start(DATE, 100, False)
        self.key = self.state["key"]

    def test_stops_for_approval_twice(self):
        with self.assertRaises(incident.Conflict):
            self.service.report(self.key)
        state = advance(self.service, self.state, "separate")
        self.assertEqual(state["choices"], ["approve", "reject"])
        with self.assertRaises(incident.Conflict):
            self.service.report(self.key)
        state = advance(self.service, state, "approve")
        self.assertFalse(state["choices"])
        self.assertEqual(len(self.service.report(self.key)), 100)

    def test_failed_check_cannot_be_approved(self):
        state = advance(self.service, self.state, "merge")
        with self.assertRaises(incident.Conflict):
            advance(self.service, state, "approve")
        self.assertNotIn("merge", state["choices"])

    def test_rejected_stays_closed(self):
        state = advance(self.service, self.state, "reject")
        with self.assertRaises(incident.Conflict):
            advance(self.service, state, "separate")
        with self.assertRaises(incident.Conflict):
            self.service.report(self.key)

    def test_reopen_checkpoint(self):
        state = advance(self.service, self.state, "drop")
        self.service.close()
        self.service = incident.Service(self.path)
        self.assertEqual(state, self.service.get(self.key))
        result = advance(self.service, state, "separate")
        self.assertEqual(len(result["history"]), 2)

    def test_stale_tab(self):
        advance(self.service, self.state, "drop")
        with self.assertRaises(incident.Conflict):
            advance(self.service, self.state, "separate")

    def test_concurrent_decisions(self):
        def attempt(plan):
            try:
                advance(self.service, self.state, plan)
                return True
            except incident.Conflict:
                return False

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(
                sum(pool.map(attempt, ["drop", "merge", "separate", "reject"])), 1
            )

    def test_report_reverified(self):
        state = advance(self.service, self.state, "separate")
        advance(self.service, state, "approve")
        with patch("ledger.transform", return_value=[(1, 0, 0)]):
            with self.assertRaises(ValueError):
                self.service.report(self.key)

    def test_changed_snapshot_cannot_be_approved(self):
        state = advance(self.service, self.state, "separate")
        with patch.dict(ledger.MANIFEST["files"][DATE], sha256="new-version"):
            with self.assertRaises(ValueError):
                advance(self.service, state, "approve")
        with self.assertRaises(incident.Conflict):
            self.service.report(self.key)

    def test_cross_incident_replay(self):
        other = self.service.start(DATE, 100, False)
        with self.assertRaises(incident.Conflict):
            self.service.advance(other["key"], self.state["revision"], "drop")


class API(TestCase):
    def setUp(self):
        self.app = create(":memory:")
        self.transport = httpx.ASGITransport(app=self.app)

    def request(self, path, body=None):
        async def send():
            async with httpx.AsyncClient(
                transport=self.transport, base_url="http://test"
            ) as client:
                if body is None:
                    return await client.get(path)
                return await client.post(path, json=body)

        return asyncio.run(send())

    def test_inputs(self):
        for bad in [
            dict(day="unknown"),
            dict(count=0),
            dict(count=1001),
            dict(count=True),
            dict(live="yes"),
            dict(sql="x"),
        ]:
            self.assertEqual(
                self.request(
                    "/api/incidents", dict(day=DATE, count=10) | bad
                ).status_code,
                422,
            )

    def test_api_download(self):
        state = self.request("/api/incidents", dict(day=DATE, count=77)).json()
        path = "/api/incidents/" + state["key"]
        self.assertEqual(self.request(path + "/report.csv").status_code, 409)
        for act in ["drop", "merge", "separate", "approve"]:
            body = dict(action=act, revision=state["revision"])
            state = self.request(path + "/decisions", body).json()
            self.assertEqual(self.request(path + "/decisions", body).status_code, 409)
        rows = list(csv.DictReader(StringIO(self.request(path + "/report.csv").text)))
        self.assertEqual(len(rows), 77)
        self.assertEqual(
            sum(int(r["combined_cents"]) for r in rows),
            state["change"]["expected"]["total"],
        )

    def test_no_model_without_opt_in(self):
        with patch("retrieval.generate") as llm:
            result = self.request("/api/ask", dict(question="airport_fee")).json()
            self.assertEqual(result["mode"], "extractive")
            llm.assert_not_called()

    def test_assets(self):
        for url in ("/", "/assets/app.js", "/assets/style.css", "/api/config", "/docs"):
            self.assertEqual(self.request(url).status_code, 200)
