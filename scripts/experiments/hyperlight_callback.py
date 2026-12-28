# /// script
# requires-python = ">=3.11,<3.15"
# dependencies = [
#     "hyperlight-sandbox==0.10.0",
#     "hyperlight-sandbox-backend-wasm==0.10.0",
#     "hyperlight-sandbox-python-guest==0.10.0",
# ]
# ///
"""Compare host callback return with SDK result conversion on a real Python guest."""

import importlib
import os


def main() -> None:
    """Use a second guest observation to distinguish two identical run outcomes."""
    os.environ["HYPERLIGHT_MAX_SURROGATES"] = "0"
    sdk = importlib.import_module("hyperlight_sandbox")
    sandbox = sdk.Sandbox(
        backend="wasm", module="python_guest.path", heap_size="400Mi", stack_size="200Mi"
    )
    returned = 0

    def reply(valid: bool) -> dict[object, str]:
        nonlocal returned
        result: dict[object, str] = {"key" if valid else 1: "value"}
        returned += 1
        return result

    sandbox.register_tool("reply", reply)
    for expected, valid in enumerate((True, False), start=1):
        run = sandbox.run(f"""
try:
    result = call_tool("reply", valid={valid})
    outcome = "value" if result == {{"key": "value"}} else "unexpected"
except Exception as exc:
    outcome = str(exc)
""")
        print("returned", returned, "run", run.exit_code, repr(run.stdout), repr(run.stderr))
        observation = sandbox.run("print(outcome)")
        outcome = observation.stdout.strip()
        print("guest", outcome)
        if returned != expected or run.exit_code != 0 or run.stdout or run.stderr:
            raise RuntimeError("expected one callback and a clean guest exit")
        if observation.exit_code != 0 or observation.stderr:
            raise RuntimeError("could not read the guest observation")
        if not (outcome == "value" if valid else "TypeError" in outcome and "int" in outcome):
            raise RuntimeError("unexpected conversion result")


if __name__ == "__main__":
    main()
