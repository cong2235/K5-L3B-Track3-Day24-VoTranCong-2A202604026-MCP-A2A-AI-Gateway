"""AG-UI run loop: investigation (runs your ``solve_case``) and chat (answers from its output)."""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from ag_ui.core import (
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder

from student_agent.cases import CASE_ID_PATTERN
from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter

from .chat import answer
from .observe import ObservingGateway, ObservingTrace, RunEmitter, delta, initial_state

GatewayFactory = Callable[[], AbstractAsyncContextManager[ResilientGateway]]
Solver = Callable[..., Any]
TOKEN = re.compile(r"[A-Z0-9][A-Z0-9_-]{2,63}")


class AguiService:
    """Holds what one server needs: how to load cases, get a gateway, and remember threads."""

    def __init__(self, root: Path, solver: Solver, gateway_factory: GatewayFactory,
                 trace_path: Path | None = None) -> None:
        self.root = Path(root)
        self.solver = solver
        self.gateway_factory = gateway_factory
        self.contracts = Contracts(self.root / "contracts" / "schemas")
        # Demo trace goes to its own file, never into the graded traces/trace.jsonl.
        self.trace_path = trace_path or self.root / "traces" / "agui-trace.jsonl"
        self.threads: dict[str, dict[str, Any]] = {}  # thread_id -> {"case_id", "output"}

    def case_ids(self) -> list[str]:
        folder = self.root / "inputs"
        return sorted(p.stem for p in folder.glob("*.json") if CASE_ID_PATTERN.fullmatch(p.stem))

    def load_case(self, case_id: str) -> dict[str, Any]:
        import json

        if not CASE_ID_PATTERN.fullmatch(case_id) or case_id not in self.case_ids():
            raise ValueError(f"unknown case_id {case_id!r}")
        return json.loads((self.root / "inputs" / f"{case_id}.json").read_text(encoding="utf-8"))

    def requested_case(self, run: RunAgentInput) -> str | None:
        props = run.forwarded_props if isinstance(run.forwarded_props, dict) else {}
        candidate = props.get("case_id")
        if isinstance(candidate, str) and candidate:
            return candidate
        known = set(self.case_ids())
        for token in TOKEN.findall(last_user_text(run)):
            if token in known:
                return token
        return None


def last_user_text(run: RunAgentInput) -> str:
    for message in reversed(run.messages):
        if getattr(message, "role", None) == "user":
            content = getattr(message, "content", "")
            return content if isinstance(content, str) else ""
    return ""


def _text_events(text: str) -> list[Any]:
    message_id = f"msg_{uuid.uuid4().hex[:12]}"
    events: list[Any] = [TextMessageStartEvent(message_id=message_id, role="assistant")]
    for start in range(0, len(text), 80):
        events.append(TextMessageContentEvent(message_id=message_id, delta=text[start:start + 80]))
    events.append(TextMessageEndEvent(message_id=message_id))
    return events


def summary_text(output: dict[str, Any]) -> str:
    a, fin = output["assessment"], output["financial_resolution"]
    return (f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}). Recommended refund {fin['recommended_refund_brl']:.2f} "
            f"{fin['currency']}. Ask me about the refund, who is responsible or the evidence.")


async def run_agent(service: AguiService, run: RunAgentInput) -> AsyncIterator[str]:
    """Yield SSE frames. Always starts with RUN_STARTED and ends with exactly one of
    RUN_FINISHED / RUN_ERROR."""
    encoder = EventEncoder()
    yield encoder.encode(RunStartedEvent(thread_id=run.thread_id, run_id=run.run_id))
    try:
        case_id = service.requested_case(run)
        if case_id is None:
            thread = service.threads.get(run.thread_id)
            if thread is None:
                text = "Tell me a case id to investigate, for example L3A_MOCK_001."
            else:
                text = answer(last_user_text(run), thread["output"])
            for event in _text_events(text):
                yield encoder.encode(event)
        else:
            async for frame in _investigate(service, run, case_id, encoder):
                yield frame
    except Exception as exc:  # noqa: BLE001 - any failure must end the stream cleanly
        yield encoder.encode(RunErrorEvent(message=f"{type(exc).__name__}: {exc}"[:300]))
        return
    yield encoder.encode(RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id))


async def _investigate(service: AguiService, run: RunAgentInput, case_id: str,
                       encoder: EventEncoder) -> AsyncIterator[str]:
    case = service.load_case(case_id)
    queue: asyncio.Queue[Any] = asyncio.Queue()
    emitter = RunEmitter(queue.put_nowait)
    state = initial_state(case_id)
    yield encoder.encode(StateSnapshotEvent(snapshot=state))

    async def work() -> dict[str, Any]:
        trace = ObservingTrace(TraceWriter(service.trace_path, service.contracts), emitter)
        trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
        async with service.gateway_factory() as inner:
            output = await service.solver(case, ObservingGateway(inner, emitter), trace)
        trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
        return output

    task = asyncio.ensure_future(work())
    try:
        while True:
            getter = asyncio.ensure_future(queue.get())
            done, _ = await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield encoder.encode(getter.result())
                continue
            getter.cancel()
            break
        while not queue.empty():  # events produced just before the task finished
            yield encoder.encode(queue.get_nowait())
        output = task.result()  # re-raises a solver failure -> RUN_ERROR in run_agent
        emitter.close_steps()
        while not queue.empty():
            yield encoder.encode(queue.get_nowait())
    except Exception:
        # Solver failed: close the open steps so STEP_STARTED/STEP_FINISHED stay paired, then
        # let run_agent turn it into RUN_ERROR (nothing is sent after that).
        emitter.close_steps()
        while not queue.empty():
            yield encoder.encode(queue.get_nowait())
        raise
    except BaseException:
        # Client went away (tab closed): stop the investigation. It is read-only (idempotent
        # gateway calls, no output written), so cancelling loses nothing.
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        raise
    service.threads[run.thread_id] = {"case_id": case_id, "output": output}
    yield encoder.encode(delta({"op": "replace", "path": "/output", "value": output},
                               {"op": "replace", "path": "/status", "value": "done"}))
    for event in _text_events(summary_text(output)):
        yield encoder.encode(event)
