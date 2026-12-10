from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path

import pytest
from mcp import Client

from advanced.case_review.server import RESOURCE_URI, build_server


def sync(fn):  # the repo has no async pytest plugin; run each coroutine test with asyncio.run
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


REF_A = "ev_MOCK_aaaaaaaaaaaaaaaaaaaaaaaa"
REF_B = "ev_MOCK_bbbbbbbbbbbbbbbbbbbbbbbb"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "case_id": "L3A_MOCK_001",
        "assessment": {"primary_issue": "duplicate_charge", "case_status": "action_required",
                       "confidence": 0.95},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "X_Y_Z", "rank": 1}],
                                "responsible_parties": [{"party_type": "payment_provider",
                                                         "party_id": None}]},
        "evidence_refs": [REF_A, REF_B],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 10.0,
                                 "refund_lines": [{"reason_code": "DUP", "amount_brl": 10.0,
                                                   "entity_id": "pay_1"}]},
        "resolution_actions": ["REFUND"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_001.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        {"case_id": "L3A_MOCK_001", "event_type": "tool_result_consumed", "actor": "payment-agent",
         "tool_name": "get_payments", "evidence_refs": [REF_A], "occurred_at": "t1"},
        {"case_id": "L3A_MOCK_002", "event_type": "tool_result_consumed", "actor": "order-agent",
         "evidence_refs": [REF_B], "occurred_at": "t2"},
        {"case_id": "L3A_MOCK_001", "event_type": "verification_completed", "actor": "verifier",
         "decision_code": "PASS", "occurred_at": "t3"},
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return tmp_path


@sync
async def test_tools_expose_ui_metadata(root: Path) -> None:
    async with Client(build_server(root)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert tools["review_case"].meta["ui"]["resourceUri"] == RESOURCE_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert {"list_cases", "list_flagged"} <= set(tools)


@sync
async def test_ui_resource_has_app_mime(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.read_resource(RESOURCE_URI)
    content = result.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    assert "ui/initialize" in content.text and "innerHTML" not in content.text


@sync
async def test_review_detects_unlinked_evidence(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
    review = result.structured_content
    links = {e["evidence_ref"]: e["consumed_by"] for e in review["evidence"]}
    assert links[REF_A] == ["payment-agent"]
    assert links[REF_B] == []  # consumed only by another case's event: not linked here
    assert [t["event_type"] for t in review["timeline"]] == [
        "tool_result_consumed", "verification_completed"]
    assert "UNLINKED" in result.content[0].text and REF_B in result.content[0].text


@pytest.mark.parametrize("bad", ["../secrets", "..\\x", "l3a_mock_001", "A/B", ""])
@sync
async def test_path_traversal_rejected(root: Path, bad: str) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": bad})
    assert result.is_error


@sync
async def test_flag_is_idempotent_and_does_not_touch_outputs(root: Path) -> None:
    before = (root / "outputs" / "L3A_MOCK_001.json").read_bytes()
    args = {"case_id": "L3A_MOCK_001", "reason_code": "NEEDS_SECOND_LOOK"}
    async with Client(build_server(root)) as client:
        first = await client.call_tool("flag_case", args)
        second = await client.call_tool("flag_case", args)
        flagged = await client.call_tool("list_flagged", {})
        bad = await client.call_tool("flag_case", {**args, "reason_code": "lower"})
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and len(flagged.structured_content["flags"]) == 1
    assert bad.is_error
    assert (root / "outputs" / "L3A_MOCK_001.json").read_bytes() == before


@sync
async def test_list_cases(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("list_cases", {})
    assert result.structured_content["case_ids"] == ["L3A_MOCK_001"]
