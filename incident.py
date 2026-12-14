"""LangGraph controls analysis, operator choices, repair trials and release."""

from datetime import datetime, timezone
import sqlite3
from threading import Lock
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START, END, StateGraph
from langgraph.types import interrupt, Command

import ledger
import retrieval


class Incident(TypedDict, total=False):
    day: str
    count: int
    live: bool
    change: dict
    question: str
    excerpts: list[dict]
    finding: dict
    action: str
    history: list[dict]
    released: str


def inspect(state):
    return {"change": ledger.detect(state["day"], state["count"])}


def retrieve(state):
    field = next(key for key in state["change"]["added"] if key.endswith("_fee"))
    question = f"Are {field} and {ledger.STATE} the same charge? How should a congestion report treat them?"
    return {"question": question, "excerpts": retrieval.lookup(question)}


def diagnose(state):
    required = [f"2025:{key}" for key in (ledger.STATE, ledger.ZONE)]
    result = retrieval.answer(
        state["question"], state["excerpts"], state["live"], required
    )
    return {"finding": result}


def choices(state):
    if state.get("released") or state.get("action") == "reject":
        return []
    if state["history"] and state["history"][-1]["passed"]:
        return ["approve", "reject"]
    return [
        key
        for key in ledger.PLANS
        if key not in {item["plan"] for item in state["history"]}
    ] + ["reject"]


def review(state):
    options = choices(state)
    action = interrupt({"choices": options})
    if action not in options:
        raise ValueError("Invalid transition")
    return {"action": action}


def verify(state):
    if state["change"]["hash"] != ledger.MANIFEST["files"][state["day"]]["sha256"]:
        raise ValueError("Source version changed")
    result = ledger.trial(state["day"], state["count"], state["action"])
    return {"history": [*state["history"], result]}


def release(state):
    if state["action"] != "approve" or not state["history"][-1]["passed"]:
        raise ValueError("A passing repair and approval are required")
    checked_rows(state)
    return {"released": datetime.now(timezone.utc).isoformat()}


def checked_rows(state):
    day, count = state["day"], state["count"]
    attempt = state["history"][-1]
    if state["change"]["hash"] != ledger.MANIFEST["files"][day]["sha256"]:
        raise ValueError("Source version changed")
    rows = ledger.transform(day, count, attempt["plan"])
    result = ledger.audit(ledger.source(day, count), rows)
    if not result["passed"] or result["actual"] != attempt["actual"]:
        raise ValueError("Reconciliation changed")
    return rows


def build(saver):
    graph = StateGraph(Incident)
    for fn in (inspect, retrieve, diagnose, review, verify, release):
        graph.add_node(fn.__name__, fn)
    graph.add_edge(START, "inspect")
    graph.add_edge("inspect", "retrieve")
    graph.add_edge("retrieve", "diagnose")
    graph.add_edge("diagnose", "review")
    graph.add_conditional_edges(
        "review",
        lambda s: s["action"],
        {
            **{plan: "verify" for plan in ledger.PLANS},
            "approve": "release",
            "reject": END,
        },
    )
    graph.add_edge("verify", "review")
    graph.add_edge("release", END)
    return graph.compile(checkpointer=saver)


class Conflict(Exception):
    pass


def config(key):
    return {"configurable": {"thread_id": key}}


class Service:
    """One web worker; transitions compare the previously observed checkpoint ID."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.graph = build(SqliteSaver(self.db))
        self.lock = Lock()

    def close(self):
        self.db.close()

    def start(self, day, count, live):
        key = uuid4().hex
        self.graph.invoke(
            {"day": day, "count": count, "live": live, "history": []}, config(key)
        )
        return self.get(key)

    def get(self, key):
        snap = self.graph.get_state(config(key))
        if not snap.values:
            raise KeyError("Incident not found")
        if snap.next and (
            snap.next != ("review",) or not any(task.interrupts for task in snap.tasks)
        ):
            raise Conflict("Incomplete step. Start a new incident.")
        state = snap.values
        revision = snap.config["configurable"]["checkpoint_id"]
        return {**state, "key": key, "revision": revision, "choices": choices(state)}

    def advance(self, key, revision, action):
        with self.lock:
            current = self.get(key)
            if current["revision"] != revision or action not in current["choices"]:
                raise Conflict("Stale or invalid decision. Reload the incident.")
            self.graph.invoke(Command(resume=action), config(key))
            return self.get(key)

    def report(self, key):
        state = self.get(key)
        if not state.get("released"):
            raise Conflict("Report not approved")
        return checked_rows(state)
