"""Keep the optional CodeAct image bound to its inputs and both backend checks."""

import asyncio
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from azure.containerapps.sandbox import aio
from azure.core.exceptions import ResourceNotFoundError
from maf_sandbox_acas import AcasSandboxBackend

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import codeact_tools_qualification as qualification  # noqa: E402
from image_layer_archive import ACAS_PROFILES  # noqa: E402
from select_image_security import affected  # noqa: E402


@pytest.mark.parametrize("filename", ["Dockerfile", "install.py", "image.json", "test_crypto.ps1"])
def test_shared_inputs_select_both_profiles(filename):
    assert set(affected("images/shell-sandbox/" + filename)) == {"shell", "codeact-tools"}


def test_codeact_target_uses_common_interpreters_and_checksum_pinned_jq():
    assert "codeact-tools" in ACAS_PROFILES
    recipe = (ROOT / "images/shell-sandbox/Dockerfile").read_text()
    common, tools = recipe.split("FROM runtime AS codeact-runtime")
    assert "libssl3" not in common and "libcrypto3" not in common
    assert "openssl-4.0-libssl>=4.0.4-r0" in common
    assert "openssl-4.0-libcrypto>=4.0.4-r0" in common
    assert "/recipe/install.py bash " in common and "/recipe/install.py powershell " in common
    tools = tools.split("FROM python:")[0]
    assert "FROM scratch AS codeact-tools" in tools and "USER 0" in tools
    assert "--exclude='./dev/*'" in tools
    manifest = "images/shell-sandbox/codeact-tools.json"
    assert affected(manifest) == ("codeact-tools",)
    assert (
        "COPY codeact-tools.json /recipe/image.json" in tools and "/recipe/install.py jq " in tools
    )
    jq = json.loads((ROOT / manifest).read_text())["jq"]
    assert re.fullmatch(r"[a-f0-9]{64}", jq["sha256"])
    assert jq["url"] == f"https://apk.cgr.dev/chainguard/x86_64/jq-{jq['version']}.apk"


@pytest.mark.parametrize(
    "reference",
    ["codeact-tools:latest", "ghcr.io/sokolaidev/maf-extensions/shell@sha256:" + "a" * 64],
)
def test_acas_refuses_other_profiles_and_mutable_tags_before_azure(reference):
    with pytest.raises(ValueError, match="codeact-tools registry digest"):
        asyncio.run(qualification.check_acas(reference))


@pytest.mark.parametrize("fails", [False, True])
def test_acas_uses_the_imported_digest_and_checks_cleanup_after_the_call(monkeypatch, fails):
    reference = (
        "ghcr.io/sokolaidev/maf-extensions/codeact-tools@sha256:" + ("a" if fails else "b") * 64
    )
    for key in ("ENDPOINT", "SUBSCRIPTION_ID", "RESOURCE_GROUP", "GROUP"):
        monkeypatch.setenv("ACAS_SANDBOX_" + key, "test")

    async def disk_images():
        yield SimpleNamespace(id="disk", image=SimpleNamespace(base=reference))

    client = MagicMock()
    client.list_disk_images = disk_images
    get = AsyncMock(side_effect=ResourceNotFoundError())
    client.get_sandbox_client.return_value.get = get
    client.__aenter__.return_value = client
    monkeypatch.setattr(aio, "SandboxGroupClient", lambda **kw: client)
    close = AsyncMock()
    monkeypatch.setattr(AcasSandboxBackend, "aclose", close)

    async def exercise(backend, image, scope, instances, *, disk_image):
        assert image == reference and disk_image == "disk"
        instances.append("instance")
        if fails:
            raise ValueError("tool failed")
        return {"output": "result.txt"}

    monkeypatch.setattr(qualification, "exercise", exercise)
    if fails:
        with pytest.raises(ValueError, match="tool failed"):
            asyncio.run(qualification.check_acas(reference))
    else:
        report = asyncio.run(qualification.check_acas(reference))
        assert report["diskImage"] == "disk" and report["sandboxesRemaining"] == []
    client.get_sandbox_client.assert_called_once_with("instance")
    get.assert_awaited_once()
    close.assert_awaited_once()
