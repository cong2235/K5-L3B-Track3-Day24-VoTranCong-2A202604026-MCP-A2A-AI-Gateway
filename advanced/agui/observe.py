"""Observation layer: turns gateway calls and trace events into AG-UI events.

``solve_case`` is not modified. It receives an ``ObservingGateway`` / ``ObservingTrace`` that have
the same interface as ``ResilientGateway`` / ``TraceWriter`` and forward to the real ones.

Privacy: TOOL_CALL_RESULT carries only ``{evidence_ref, domain, found}`` (or the error kind), never
the evidence ``data``; trace events carry only decision codes and refs (no prompts, no reasoning).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from ag_ui.core import (
    StateDeltaEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter

Sink = Callable[[Any], None]
TIMELINE_FIELDS = ("occurred_at", "event_type", "actor", "target", "decision_code", "tool_name",
                   "evidence_refs")


def initial_state(case_id: str) -> dict[str, Any]:
    return {"status": "running", "case_id": case_id, "timeline": [], "steps": [],
            "stats": {"tool_calls": 0, "retries": 0, "errors": 0}, "output": None}


def delta(*operations: dict[str, Any]) -> StateDeltaEvent:
    return StateDeltaEvent(delta=list(operations))


class RunEmitter:
    """Single ordered stream of AG-UI events for one run, plus the counters behind them."""

    def __init__(self, sink: Sink) -> None:
        self.sink = sink
        self.open_steps: list[str] = []
        self.tool_calls = 0
        self.retries_seen = 0
        self.errors = 0

    def close_steps(self) -> None:
        while self.open_steps:
            self.sink(StepFinishedEvent(step_name=self.open_steps.pop()))

    def trace_event(self, event: dict[str, Any]) -> None:
        kind = event["event_type"]
        if kind == "task_assigned" and event.get("target"):
            self.open_steps.append(event["target"])
            self.sink(StepStartedEvent(step_name=event["target"]))
        elif kind == "handoff" and event["actor"] in self.open_steps:
            self.open_steps.remove(event["actor"])
            self.sink(StepFinishedEvent(step_name=event["actor"]))
        entry = {k: event[k] for k in TIMELINE_FIELDS if k in event}
        self.sink(delta({"op": "add", "path": "/timeline/-", "value": entry}))

    def tool_call(self, tool: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        self.tool_calls += 1
        call_id = f"call_{self.tool_calls}_{uuid.uuid4().hex[:8]}"
        self.sink(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool))
        self.sink(ToolCallArgsEvent(tool_call_id=call_id, delta=json.dumps(args, sort_keys=True)))
        self.sink(ToolCallEndEvent(tool_call_id=call_id))
        self.sink(ToolCallResultEvent(message_id=f"msg_{call_id}", tool_call_id=call_id,
                                      content=json.dumps(result, sort_keys=True), role="tool"))
        if "error" in result:
            self.errors += 1
        self.sink(delta(
            {"op": "replace", "path": "/stats/tool_calls", "value": self.tool_calls},
            {"op": "replace", "path": "/stats/errors", "value": self.errors}))

    def retries(self, total: int) -> None:
        if total != self.retries_seen:
            self.retries_seen = total
            self.sink(delta({"op": "replace", "path": "/stats/retries", "value": total}))


def summarize_evidence(evidence: dict[str, Any], attempts_retried: int) -> dict[str, Any]:
    data = evidence.get("data") or {}
    return {"evidence_ref": evidence["evidence_ref"], "domain": evidence.get("domain"),
            "found": bool(data.get("found", True)), "retried": attempts_retried}


class ObservingGateway:
    """Same ``call`` / ``try_call`` interface as ``ResilientGateway``; reports each logical call."""

    def __init__(self, inner: ResilientGateway, emitter: RunEmitter) -> None:
        self._inner = inner
        self._emit = emitter
        self.stats = inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        before = self._inner.stats.retries
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            self._emit.tool_call(tool_name, arguments, {
                "error": exc.kind.value, "retried": self._inner.stats.retries - before})
            self._emit.retries(self._inner.stats.retries)
            raise
        self._emit.tool_call(tool_name, arguments,
                             summarize_evidence(evidence, self._inner.stats.retries - before))
        self._emit.retries(self._inner.stats.retries)
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        before = self._inner.stats.retries
        outcome = await self._inner.try_call(tool_name, case_id=case_id, **arguments)
        retried = self._inner.stats.retries - before
        if outcome.ok and outcome.evidence is not None:
            self._emit.tool_call(tool_name, arguments, summarize_evidence(outcome.evidence, retried))
        else:
            kind = outcome.error_kind.value if outcome.error_kind else "unknown"
            self._emit.tool_call(tool_name, arguments, {"error": kind, "retried": retried})
        self._emit.retries(self._inner.stats.retries)
        return outcome


class ObservingTrace:
    """Writes the real trace (to the demo's own file) and mirrors every event to the stream."""

    def __init__(self, writer: TraceWriter, emitter: RunEmitter) -> None:
        self._writer = writer
        self._emit = emitter

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._writer.emit(**kwargs)
        self._emit.trace_event(event)
        return event
