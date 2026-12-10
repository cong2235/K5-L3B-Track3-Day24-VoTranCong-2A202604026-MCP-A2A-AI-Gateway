"""Chat over a finished investigation: answers come only from the output already produced."""

from __future__ import annotations

import re
from typing import Any

HELP = ("I can answer from the finished investigation: ask about the refund amount, who is "
        "responsible, the evidence, the conclusion, data conflicts, confidence or next actions.")


def answer(question: str, output: dict[str, Any]) -> str:
    """Answer every intent the question mentions (joined), using only ``output``."""
    q = question.lower()
    a, fin = output["assessment"], output["financial_resolution"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    parts: list[str] = []
    if re.search(r"refund|how much|amount|pay back|money", q):
        if not fin["refund_lines"]:
            parts.append(f"No refund is recommended for {output['case_id']} (0.00 {fin['currency']}).")
        else:
            lines = "; ".join(f"{x['reason_code']} {x['amount_brl']:.2f} on {x['entity_id']}"
                              for x in fin["refund_lines"])
            parts.append(f"Recommended refund: {fin['recommended_refund_brl']:.2f} "
                         f"{fin['currency']} ({lines}).")
    if re.search(r"who|responsib|fault|blame", q):
        parts.append("Responsible: " + ", ".join(
            f"{p['party_type']}" + (f" ({p['party_id']})" if p["party_id"] else "")
            for p in parties) + ".")
    if re.search(r"evidence|proof|\brefs?\b|source", q):
        refs = output["evidence_refs"]
        parts.append(f"{len(refs)} evidence ref(s): " + ", ".join(refs) if refs
                     else "No evidence refs.")
    if re.search(r"conflict|disagree|mismatch between", q):
        conflicts = output["data_conflicts"]
        parts.append("No data conflicts were found." if not conflicts else "; ".join(
            f"{c['field']}: {' vs '.join(c['sources'])}, used {c['selected_source']} "
            f"({c['resolution_code']})" for c in conflicts))
    if re.search(r"confiden|sure|certain", q):
        parts.append(f"Confidence is {a['confidence']}.")
    if re.search(r"action|next|do now|resolution", q):
        parts.append("Actions: " + ", ".join(output["resolution_actions"] or ["none"]) + ".")
    if not parts and re.search(r"why|what|issue|conclusion|status|result|summary", q):
        causes = ", ".join(c["cause_code"] for c in output["root_cause_analysis"]["ranked_causes"])
        parts.append(f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
                     f"{a['confidence']}); cause: {causes}.")
    return " ".join(parts) or HELP
