"""Tiny RFC 6902 subset (add / replace / remove) used by the STATE_DELTA events."""

from __future__ import annotations

import copy
from typing import Any


def _walk(doc: Any, parts: list[str]) -> tuple[Any, str]:
    for part in parts[:-1]:
        doc = doc[int(part)] if isinstance(doc, list) else doc[part]
    return doc, parts[-1]


def apply_patch(state: Any, operations: list[dict[str, Any]]) -> Any:
    """Return a new state with ``operations`` applied in order (input is not mutated)."""
    doc = copy.deepcopy(state)
    for op in operations:
        path = op["path"]
        if path == "":
            if op["op"] in {"add", "replace"}:
                doc = copy.deepcopy(op["value"])
                continue
            raise ValueError("cannot remove the document root")
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.lstrip("/").split("/")]
        parent, key = _walk(doc, parts)
        if isinstance(parent, list):
            if op["op"] == "add":
                parent.append(op["value"]) if key == "-" else parent.insert(int(key), op["value"])
            elif op["op"] == "replace":
                parent[int(key)] = op["value"]
            elif op["op"] == "remove":
                del parent[int(key)]
            else:
                raise ValueError(f"unsupported op {op['op']}")
        else:
            if op["op"] in {"add", "replace"}:
                if op["op"] == "replace" and key not in parent:
                    raise KeyError(path)
                parent[key] = op["value"]
            elif op["op"] == "remove":
                del parent[key]
            else:
                raise ValueError(f"unsupported op {op['op']}")
    return doc
