"""Native Wolfi Python must be present in every selected runtime recipe."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from image_profile_inputs import RUNTIME_RECIPES, reported_inputs  # noqa: E402
from select_image_security import affected  # noqa: E402

pytestmark = pytest.mark.workflow


@pytest.mark.parametrize(
    "profile",
    [
        "codeact-tools",
        "shell",
        "document",
        "drawio",
        "drawio-export",
        "hyperlight-aks-probe",
        "terraform-random",
        "opentofu-random",
        "terraform-avm",
        "opentofu-avm",
    ],
)
def test_native_python_runtime_is_selected_and_retained(profile):
    recipe = RUNTIME_RECIPES[profile]
    assert profile in affected(recipe)
    assert recipe in reported_inputs(profile, None)
    source = (ROOT / recipe).read_text(encoding="utf-8")
    runtime = source.split("FROM cgr.dev/chainguard/wolfi-base:", 1)[1].split("\nFROM ", 1)[0]
    if profile not in {"shell", "codeact-tools", "drawio-export"}:
        assert "RUN apk add --no-cache python-3.14" in source
        runtime = source.rsplit("FROM wolfi AS ", 1)[1].split("\nFROM ", 1)[0]
        assert "--keys-dir /packages" in runtime and "/packages/*.apk" in runtime
    else:
        install = runtime.split("apk add --no-cache ", 1)[1].split("&&", 1)[0]
        assert "python-3.14" in install.split()
    assert "sys.version_info[:2] == (3, 14)" in runtime
    assert "ssl.HAS_PSK" in runtime
    assert "from=python-packages" not in source
    assert "--allow-untrusted" not in source
    if profile in {"document", "drawio-export", "hyperlight-aks-probe"}:
        assert ("py3.14-pip" if profile == "drawio-export" else "-m venv") in runtime
        assert "--require-hashes" in runtime
    if profile in {"document", "drawio-export"}:
        assert "--target /usr/lib/python3.14/site-packages" in runtime


def test_hyperlight_image_selection_is_separate_from_code_qualification():
    jobs = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text("utf-8"))["jobs"]
    changes = jobs["changes"]
    assert changes["outputs"]["hyperlight"] == "${{ steps.images.outputs.hyperlight }}"
    selector = next(s for s in changes["steps"] if s.get("id") == "images")
    assert selector["run"] == "python3 scripts/select_image_security.py"
    steps = jobs["hyperlight-linux-worker"]["steps"]
    build = next(s for s in steps if "scripts/build_hyperlight_aks_image.py" in s.get("run", ""))
    assert "needs.changes.outputs.hyperlight == 'true'" in build["if"]
    assert "steps.hyperlight-image.outputs.build == 'true'" in build["if"]
