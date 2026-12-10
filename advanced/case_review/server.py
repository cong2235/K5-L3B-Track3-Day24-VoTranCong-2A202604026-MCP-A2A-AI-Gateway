"""MCP Apps server ``case-review``: read-only review of ``outputs/`` and ``traces/``.

It never talks to the Evidence Gateway and never creates or edits ``ev_...`` refs. The only thing
it writes is ``review/flags.jsonl`` (an operator's "look again" mark).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

RESOURCE_URI = "ui://case-review/review.html"
REASON_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML_PATH = Path(__file__).with_name("review.html")


def _valid_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ToolError("invalid case_id")
    return case_id


class CaseStore:
    """Read-only view over outputs/ and traces/, plus the flag file."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"

    def case_ids(self) -> list[str]:
        if not self.outputs.is_dir():
            return []
        return sorted(p.stem for p in self.outputs.glob("*.json") if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs / f"{_valid_case_id(case_id)}.json"
        if not path.is_file():
            raise ToolError(f"no output for {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        for line in self.trace_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("case_id") == case_id:
                events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        return [json.loads(x) for x in self.flags_path.read_text(encoding="utf-8").splitlines()
                if x.strip()]

    def flag(self, case_id: str, reason_code: str) -> bool:
        """Append one flag; True if created, False if the pair already existed (idempotent)."""
        _valid_case_id(case_id)
        if not isinstance(reason_code, str) or not REASON_PATTERN.fullmatch(reason_code):
            raise ToolError("invalid reason_code")
        if (case_id, reason_code) in {(f["case_id"], f["reason_code"]) for f in self.flags()}:
            return False
        self.output(case_id)  # only flag cases that have an output
        self.flags_path.parent.mkdir(parents=True, exist_ok=True)
        with self.flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"case_id": case_id, "reason_code": reason_code},
                                    separators=(",", ":")) + "\n")
        return True


def evidence_links(output: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For every cited ref: which agents ``tool_result_consumed`` it (empty list = unlinked)."""
    consumers: dict[str, list[str]] = {}
    for event in events:
        if event.get("event_type") == "tool_result_consumed":
            for ref in event.get("evidence_refs", []):
                agents = consumers.setdefault(ref, [])
                if event["actor"] not in agents:
                    agents.append(event["actor"])
    return [{"evidence_ref": ref, "consumed_by": consumers.get(ref, [])}
            for ref in output.get("evidence_refs", [])]


def build_review(store: CaseStore, case_id: str) -> dict[str, Any]:
    output = store.output(case_id)
    events = store.trace(case_id)
    flagged = any(f["case_id"] == case_id for f in store.flags())
    return {
        "case_id": case_id,
        "assessment": output["assessment"],
        "financial_resolution": output["financial_resolution"],
        "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
        "data_conflicts": output["data_conflicts"],
        "evidence": evidence_links(output, events),
        "timeline": [{k: e.get(k) for k in ("occurred_at", "actor", "event_type", "decision_code",
                                            "tool_name")} for e in events],
        "flagged": flagged,
    }


def summarize(review: dict[str, Any]) -> str:
    a, fin = review["assessment"], review["financial_resolution"]
    unlinked = [e["evidence_ref"] for e in review["evidence"] if not e["consumed_by"]]
    text = (f"{review['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}); refund {fin['recommended_refund_brl']} {fin['currency']} in "
            f"{len(fin['refund_lines'])} line(s); {len(review['data_conflicts'])} data conflict(s); "
            f"{len(review['evidence'])} evidence ref(s)")
    text += f"; UNLINKED refs: {', '.join(unlinked)}" if unlinked else "; all refs linked to a trace event"
    return text + ("; flagged" if review["flagged"] else "")


def build_server(root: Path) -> MCPServer:
    store = CaseStore(root)
    apps = Apps()

    @apps.tool(resource_uri=RESOURCE_URI, name="review_case",
               description="Show the agent's conclusion, refund lines, trace timeline and which "
                           "agent consumed each evidence ref for one case.")
    def review_case(case_id: str) -> CallToolResult:
        review = build_review(store, case_id)
        return CallToolResult(content=[TextContent(type="text", text=summarize(review))],
                              structured_content=review)

    @apps.tool(resource_uri=RESOURCE_URI, visibility=["app"], name="flag_case",
               description="Mark a case for re-review (UI only). Idempotent per (case_id, reason_code).")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        created = store.flag(case_id, reason_code)
        result = {"case_id": case_id, "reason_code": reason_code, "created": created}
        return CallToolResult(
            content=[TextContent(type="text", text=("Flagged " if created else "Already flagged ")
                                 + f"{case_id} ({reason_code})")],
            structured_content=result)

    apps.add_html_resource(RESOURCE_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review")
    server = MCPServer("case-review", extensions=[apps])

    @server.tool(description="List the case ids that have an output.")
    def list_cases() -> dict[str, Any]:
        return {"case_ids": store.case_ids()}

    @server.tool(description="List the cases flagged for re-review.")
    def list_flagged() -> dict[str, Any]:
        return {"flags": store.flags()}

    return server


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="MCP Apps case-review server (read-only)")
    parser.add_argument("--root", default=".", help="repo root holding outputs/ and traces/")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--cors-origin", action="append", default=["http://localhost:8080"],
                        help="browser origin allowed to call the HTTP transport (a web host)")
    args = parser.parse_args()
    server = build_server(Path(args.root))
    if args.transport == "stdio":
        server.run("stdio")
    else:
        import uvicorn
        from starlette.middleware.cors import CORSMiddleware

        # A browser-based host (e.g. ext-apps basic-host) calls this server from another origin.
        app = CORSMiddleware(server.streamable_http_app(), allow_origins=args.cors_origin,
                             allow_methods=["GET", "POST", "DELETE", "OPTIONS"], allow_headers=["*"],
                             expose_headers=["Mcp-Session-Id"])
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
