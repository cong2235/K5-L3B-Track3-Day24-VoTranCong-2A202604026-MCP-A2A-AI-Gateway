from __future__ import annotations

import asyncio
import functools
import json
import shutil
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput

from advanced.agui.jsonpatch import apply_patch
from advanced.agui.runner import AguiService, run_agent
from student_agent.resilience import ResilientGateway, RetryPolicy
from student_agent.workflow import solve_case

REPO = Path(__file__).resolve().parents[2]
CASE_ID = "L3A_MOCK_001"
ORDER = "o" * 32
REQUIRED = {"case_received", "task_assigned", "handoff", "verification_completed", "case_finalized"}


def sync(fn):  # the repo has no async pytest plugin
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


class FakeSource:
    """Evidence source with the same call surface as the real MCP client; one duplicate charge."""

    def __init__(self, fail_first: int = 0) -> None:
        self.calls = 0
        self.fail_first = fail_first

    async def list_tools(self) -> list[str]:
        return ["get_order"]

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> dict[str, Any]:
        self.calls += 1
        if self.calls <= self.fail_first:
            raise RuntimeError("503 service unavailable, try again")
        pay = lambda n, seq: {  # noqa: E731
            "payment_reference": f"pay_{n}", "authorization_id": "auth_1", "payment_sequential": seq,
            "payment_type": "credit_card", "payment_installments": 1, "payment_value": 110.0,
            "status": "captured", "captured_at": "2018-01-01 10:00:00"}
        data: dict[str, Any] = {
            "get_order": {"order_id": ORDER, "customer_id": "c", "order_status": "delivered",
                          "order_delivered_customer_date": "2018-01-05 10:00:00",
                          "order_estimated_delivery_date": "2018-01-20 00:00:00",
                          "order_delivered_carrier_date": "2018-01-02 10:00:00"},
            "get_order_items": {"order_id": ORDER, "found": True, "items": [{
                "item_id": f"{ORDER}#1", "order_item_id": 1, "product_id": "p", "seller_id": "s1",
                "shipping_limit_date": "2018-01-03 10:00:00", "price": 100.0,
                "freight_value": 10.0}]},
            "get_payments": {"order_id": ORDER, "found": True, "payments": [pay("a", 1), pay("b", 2)]},
            "get_shipment": {"shipment_id": "shp_1", "order_id": ORDER, "carrier_id": "car",
                             "handed_to_carrier_at": "2018-01-02 10:00:00",
                             "shipping_limit_date": "2018-01-03 10:00:00",
                             "estimated_delivery_date": "2018-01-20 00:00:00",
                             "delivered_at": "2018-01-05 10:00:00", "status": "delivered"},
            "get_refunds": {"order_id": ORDER, "found": True, "refunds": []},
            "get_policy": {"topic": args.get("topic")},
        }[tool_name]
        return {"schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": f"ev_MOCK_{self.calls:03d}{tool_name}".ljust(34, "x")[:40],
                "domain": tool_name.removeprefix("get_"), "data": data}


def make_service(tmp_path: Path, solver=solve_case, source: FakeSource | None = None) -> AguiService:
    shutil.copytree(REPO / "contracts", tmp_path / "contracts")
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / f"{CASE_ID}.json").write_text(json.dumps({
        "case_id": CASE_ID, "channel": "chat", "received_at": "2018-01-10T08:00:00Z",
        "customer_id": "c", "referenced_order_ids": [ORDER],
        "customer_message": "I was charged twice for order " + ORDER}), encoding="utf-8")
    src = source or FakeSource()

    @asynccontextmanager
    async def gateway():
        yield ResilientGateway(src, RetryPolicy(), sleep=_no_sleep)

    return AguiService(tmp_path, solver, gateway)


async def _no_sleep(_: float) -> None:
    return None


def request(thread: str, text: str, case_id: str | None = None) -> RunAgentInput:
    return RunAgentInput(thread_id=thread, run_id="r" + str(abs(hash(text)) % 10**6), state={},
                         tools=[], context=[],
                         forwarded_props={"case_id": case_id} if case_id else {},
                         messages=[{"id": "m1", "role": "user", "content": text}])


async def collect(service: AguiService, run: RunAgentInput) -> list[dict[str, Any]]:
    events = []
    async for frame in run_agent(service, run):
        assert frame.startswith("data: ") and frame.endswith("\n\n")
        events.append(json.loads(frame[len("data: "):]))
    return events


def assert_ordering(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    terminal = [i for i, t in enumerate(types) if t in {"RUN_FINISHED", "RUN_ERROR"}]
    assert terminal == [len(types) - 1], "exactly one terminal event, and it is last"
    tool = defaultdict(list)
    text = defaultdict(list)
    steps: list[str] = []
    for e in events:
        t = e["type"]
        if t.startswith("TOOL_CALL_"):
            tool[e["toolCallId"]].append(t)
        elif t.startswith("TEXT_MESSAGE_"):
            text[e["messageId"]].append(t)
        elif t == "STEP_STARTED":
            steps.append(e["stepName"])
        elif t == "STEP_FINISHED":
            steps.remove(e["stepName"])  # raises if it was never started
    assert not steps, "every STEP_STARTED has a matching STEP_FINISHED"
    for kinds in tool.values():
        assert kinds == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]
    for kinds in text.values():
        assert kinds[0] == "TEXT_MESSAGE_START" and kinds[-1] == "TEXT_MESSAGE_END"
        assert set(kinds[1:-1]) == {"TEXT_MESSAGE_CONTENT"} and len(kinds) > 2


@sync
async def test_investigation_follows_event_rules(tmp_path: Path) -> None:
    events = await collect(make_service(tmp_path), request("t1", "Investigate", CASE_ID))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    assert sum(e["type"] == "TOOL_CALL_START" for e in events) >= 6
    assert {e["stepName"] for e in events if e["type"] == "STEP_STARTED"} >= {
        "order-agent", "payment-agent", "shipment-agent", "refund-agent", "policy-agent"}


@sync
async def test_state_replay_reaches_done_with_full_timeline(tmp_path: Path) -> None:
    events = await collect(make_service(tmp_path), request("t1", "Investigate", CASE_ID))
    state: Any = None
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = e["snapshot"]
        elif e["type"] == "STATE_DELTA":
            state = apply_patch(state, e["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE_ID
    assert state["output"]["assessment"]["primary_issue"] == "duplicate_charge"
    assert {t["event_type"] for t in state["timeline"]} >= REQUIRED
    assert state["stats"]["tool_calls"] >= 6


@sync
async def test_tool_results_do_not_leak_evidence_data(tmp_path: Path) -> None:
    events = await collect(make_service(tmp_path), request("t1", "Investigate", CASE_ID))
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert results and all(set(r) <= {"evidence_ref", "domain", "found", "retried", "error"}
                           for r in results)
    assert "payment_value" not in json.dumps(events) or all(
        "payment_value" not in json.dumps(e) for e in events if e["type"].startswith("TOOL_CALL"))


@sync
async def test_follow_up_question_is_answered_from_output(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    await collect(service, request("same-thread", "Investigate", CASE_ID))
    events = await collect(service, request("same-thread", "How much is the refund?"))
    assert_ordering(events)
    answer = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "110.00" in answer and "BRL" in answer
    assert not any(e["type"].startswith("TOOL_CALL") for e in events)  # no new MCP calls
    other = await collect(service, request("other-thread", "How much is the refund?"))
    assert "case id" in "".join(e.get("delta", "") for e in other)


@sync
async def test_solver_error_becomes_run_error(tmp_path: Path) -> None:
    async def boom(case, gateway, trace):
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    events = await collect(make_service(tmp_path, solver=boom), request("t1", "Investigate", CASE_ID))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]
    assert not any(e["type"] == "RUN_FINISHED" for e in events)


@sync
async def test_unknown_case_is_a_clean_error(tmp_path: Path) -> None:
    events = await collect(make_service(tmp_path), request("t1", "x", "../../etc/passwd"))
    assert events[-1]["type"] == "RUN_ERROR" and events[0]["type"] == "RUN_STARTED"


@sync
async def test_retry_is_visible_and_run_still_finishes(tmp_path: Path) -> None:
    service = make_service(tmp_path, source=FakeSource(fail_first=2))
    events = await collect(service, request("t1", "Investigate", CASE_ID))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert results[0]["retried"] == 2  # first call needed two retries, then succeeded
    retry_deltas = [op for e in events if e["type"] == "STATE_DELTA" for op in e["delta"]
                    if op["path"] == "/stats/retries"]
    assert retry_deltas and retry_deltas[-1]["value"] == 2


@sync
async def test_closing_the_stream_cancels_the_investigation(tmp_path: Path) -> None:
    cancelled = asyncio.Event()

    async def slow(case, gateway, trace):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    stream = run_agent(make_service(tmp_path, solver=slow), request("t1", "Investigate", CASE_ID))
    await anext(stream)  # RUN_STARTED
    await anext(stream)  # STATE_SNAPSHOT
    await anext(stream)  # STATE_DELTA for case_received; then the solver sleeps, nothing queued
    nxt = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.2)
    nxt.cancel()  # the client went away
    with pytest.raises(asyncio.CancelledError):
        await nxt
    await stream.aclose()
    await asyncio.wait_for(cancelled.wait(), timeout=2)


def test_demo_trace_is_separate_from_graded_trace(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    asyncio.run(collect(service, request("t1", "Investigate", CASE_ID)))
    assert service.trace_path.name == "agui-trace.jsonl" and service.trace_path.is_file()
    assert not (tmp_path / "traces" / "trace.jsonl").exists()
