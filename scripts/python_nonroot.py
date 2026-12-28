"""Shared Docker and ACAS guest contract for the non-root conformance fixture."""

from __future__ import annotations

import json
import re
from typing import Any

PROBE = """
import json, os, sys, tempfile

with tempfile.TemporaryFile(dir=".") as marker:
    marker.write(b"guest")
    marker.seek(0)
    if marker.read() != b"guest":
        raise RuntimeError("Cannot round-trip a guest file")
print(json.dumps({
    "python": sys.version.split()[0],
    "uid": os.geteuid(),
    "gid": os.getegid(),
    "rootWritable": os.access("/", os.W_OK),
    "workDirWritable": True,
}))
"""


def validate(value: dict[str, Any]) -> None:
    """Check the observed interpreter, execution principal and work directory permissions."""
    if (
        not re.fullmatch(r"3\.14\.\d+", value.get("python", ""))
        or value.get("uid") != 10001
        or value.get("gid") != 10001
        or value.get("rootWritable") is not False
        or value.get("workDirWritable") is not True
    ):
        raise ValueError("Invalid non-root Python guest evidence")


def evidence(output: str | bytes) -> dict[str, Any]:
    """Decode and validate the guest report before retaining it."""
    value = json.loads(output)
    if not isinstance(value, dict):
        raise ValueError("Missing non-root Python guest evidence")
    validate(value)
    return value
