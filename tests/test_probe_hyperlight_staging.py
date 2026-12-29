"""Offline checks for the observations made by the standalone Hyperlight staging probe."""

from __future__ import annotations

import importlib.util
import io
import json
import runpy
import sys
import weakref
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "experiments" / "hyperlight_staging.py"
_spec = importlib.util.spec_from_file_location("hyperlight_staging", _SCRIPT)
assert _spec and _spec.loader
staging = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(staging)


def test_guest_distinguishes_read_and_write_errors(tmp_path, capsys):
    def open_fixture(path, mode):
        if path.endswith("leaf.bin") and mode == "rb":
            return io.BytesIO(b"\x00\xff")
        raise OSError(28, "unavailable")

    script = tmp_path / "guest.py"
    script.write_text(staging.GUEST, encoding="utf-8")
    runpy.run_path(str(script), init_globals={"open": open_fixture})
    assert json.loads(capsys.readouterr().out) == [["read", 28], ["write", 28]]


@pytest.mark.parametrize("removed", ["staged.bin", "deep/er/leaf.bin"])
def test_restore_gets_no_credit_for_files_lost_on_second_run(tmp_path, monkeypatch, removed):
    class Sandbox:
        def run(self, code):
            stdout = ""
            if code == staging.GUEST:
                (tmp_path / "staged.bin").write_bytes(b"edited")
                stdout = json.dumps([["unlink", 58], ["read", 28]])
            elif code != "pass":
                (tmp_path / removed).unlink()
                stdout = b"edited".hex()
            return SimpleNamespace(exit_code=0, stdout=stdout)

        def snapshot(self):
            return object()

        def restore(self, baseline):
            pytest.fail("the fixture must still be intact before restore")

    sdk = SimpleNamespace(Sandbox=lambda **kwargs: Sandbox())
    monkeypatch.setitem(sys.modules, "hyperlight_sandbox", sdk)
    with pytest.raises(RuntimeError, match="before restore"):
        staging.exercise(tmp_path)


def test_failed_exercise_releases_handle_before_cleanup(tmp_path, monkeypatch):
    class Handle:
        pass

    @contextmanager
    def temporary_directory():
        try:
            yield str(tmp_path)
        finally:
            assert handles[0]() is None

    handles = []

    def fail(root):
        handle = Handle()
        handles.append(weakref.ref(handle))
        raise ValueError("failed staging")

    monkeypatch.setenv("HYPERLIGHT_MAX_SURROGATES", "0")
    monkeypatch.setattr(staging.tempfile, "TemporaryDirectory", temporary_directory)
    monkeypatch.setattr(staging, "exercise", fail)
    with pytest.raises(RuntimeError, match="failed staging"):
        staging.main()
