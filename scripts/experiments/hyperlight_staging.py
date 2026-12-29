# /// script
# requires-python = ">=3.11,<3.15"
# dependencies = [
#     "hyperlight-sandbox==0.10.0",
#     "hyperlight-sandbox-backend-wasm==0.10.0",
#     "hyperlight-sandbox-python-guest==0.10.0",
# ]
# ///
"""Measure guest access to host-staged bytes and restore cleanup without shell commands."""

import importlib
import json
import os
import tempfile
from pathlib import Path

GUEST = """
import os, json
def observe(path):
    try:
        with open(path, "rb") as f:
            if f.read() != b"\\x00\\xff":
                return "wrong input"
    except OSError as exc:
        return ["read", exc.errno]
    try:
        with open(path, "wb") as f:
            f.write(b"edited")
    except OSError as exc:
        return ["write", exc.errno]
    try:
        os.unlink(path)
    except OSError as exc:
        return ["unlink", exc.errno]
    return "deleted"
print(json.dumps([observe("/output/staged.bin"), observe("/output/deep/er/leaf.bin")]))
"""


def exercise(root: Path) -> None:
    """Drop the SDK's directory handle before removing its backing directory."""
    sdk = importlib.import_module("hyperlight_sandbox")
    sandbox = sdk.Sandbox(
        backend="wasm",
        module="python_guest.path",
        heap_size="400Mi",
        stack_size="200Mi",
        output_dir=str(root),
        max_file_size="8Mi",
        max_total_size="32Mi",
        max_file_count=64,
    )
    warm = sandbox.run("pass")
    if warm.exit_code != 0:
        raise RuntimeError(warm.stderr)
    baseline = sandbox.snapshot()
    flat, nested = root / "staged.bin", root / "deep/er/leaf.bin"
    nested.parent.mkdir(parents=True)
    for path in (flat, nested):
        path.write_bytes(b"\x00\xff")
    run = sandbox.run(GUEST)
    if run.exit_code != 0:
        raise RuntimeError(run.stderr)
    guest = json.loads(run.stdout)

    def contents() -> list[bytes | None]:
        return [p.read_bytes() if p.exists() else None for p in (flat, nested)]

    host = contents()
    print("guest", guest, "host", host)
    second = sandbox.run('with open("/output/staged.bin", "rb") as f: print(f.read().hex())')
    if second.exit_code != 0 or second.stdout.strip() != b"edited".hex():
        raise RuntimeError("flat edit did not persist across executions")
    if guest != [["unlink", 58], ["read", 28]] or host != [b"edited", b"\x00\xff"]:
        raise RuntimeError("staging behavior differs from the 0.10.0 observation")
    if contents() != host:
        raise RuntimeError("staged files changed before restore")
    sandbox.restore(baseline)
    remaining = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
    print("remaining", remaining)
    if remaining != ["deep", "deep/er"] or not nested.parent.is_dir():
        raise RuntimeError("unexpected restore result")


def main() -> None:
    """Check the published SDK with a fresh, disposable storage root."""
    os.environ["HYPERLIGHT_MAX_SURROGATES"] = "0"
    failure = None
    with tempfile.TemporaryDirectory() as root:
        try:
            exercise(Path(root))
        except Exception as exc:  # noqa: BLE001
            # A live traceback retains the SDK directory handle during Windows cleanup.
            failure = f"{type(exc).__name__}: {exc}"
    if failure is not None:
        raise RuntimeError(failure)


if __name__ == "__main__":
    main()
