"""Import and qualify a published sandbox image before changing live-verify."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

import python_nonroot
import qualify_diagram_acas
import qualify_shell_acas
from acas_qualification import ObservedBackend, require_absent, snapshot_id
from azure.containerapps.sandbox.aio import SandboxGroupClient
from azure.identity.aio import AzureCliCredential
from check_drawio_docker import _input as drawio_input
from container_release import PREFIX, ROOT, require_digest
from container_release_history import GitHub, History
from drawio_qualification import geometry
from maf_sandbox import (
    CallerContext,
    Capability,
    Egress,
    SandboxKey,
    SandboxRouter,
    SandboxSpec,
    make_file_system_sink,
)
from maf_sandbox.maf import COMPLETED_TEXT
from maf_sandbox.testing import InMemoryStore
from maf_sandbox_acas import AcasSandboxConfig
from maf_sandbox_bicep import make_bicep_tools
from maf_sandbox_drawio import make_drawio_tools
from maf_sandbox_terraform import make_terraform_tools
from pull_live_image import ACAS_PROFILE_ENV, resolve, revision

if TYPE_CHECKING:
    from agent_framework import AgentFileStore

PROFILES = tuple(ACAS_PROFILE_ENV)
IMPORTER = ROOT / "packages/maf-sandbox-acas/scripts/import_disk_image.py"


def require_current(profile: str, image: str, version: str = "") -> None:
    """Refuse a stale selection, including an older delivery retried after a newer release."""
    snapshot = History(GitHub()).head()
    if snapshot is None or profile not in PROFILES:
        raise ValueError("Missing ACAS image catalogue or unsupported profile")
    name = snapshot.catalogue["current"][profile]
    record = snapshot.catalogue["releases"][name]
    if (
        record["profile"] != profile
        or record["state"] != "completed"
        or record["delivery"] != "complete"
        or (version and name != f"{profile}/{version}")
        or image != f"{PREFIX}/{profile}@{require_digest(record['registryDigest'])}"
    ):
        raise ValueError(
            f"{profile} does not match the delivered image. Run Publish ACAS image on main."
        )


async def ensure_snapshot(client: SandboxGroupClient, config: AcasSandboxConfig, image: str) -> str:
    """Reuse an exact import or wait for the importer's completed operation."""
    if existing := await snapshot_id(client, image):
        return existing
    result = subprocess.run(
        [
            sys.executable,
            str(IMPORTER),
            "--endpoint",
            config.endpoint,
            "--subscription",
            config.subscription_id,
            "--resource-group",
            config.resource_group,
            "--group",
            config.sandbox_group,
            "--image",
            image,
        ],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=1800,
    )
    imported = await snapshot_id(client, image)
    if not imported or imported != result.stdout.strip():
        raise ValueError("ACAS did not list the newly imported snapshot for this digest")
    return imported


def verify_result(rendered: list[str], engine: str, version: str) -> None:
    """Require the pinned engine and the provider schema error in sample 20."""
    lines = "\n".join(rendered).splitlines()
    expected = f"{engine} {version}: validation FAIL (1 errors, 0 warnings); formatting PASS."
    diagnostics = [json.loads(line) for line in lines if line.startswith("{")]
    errors = [item for item in diagnostics if item.get("severity") == "error"]
    if (
        not lines
        or lines[0] != COMPLETED_TEXT
        or "Result: invalid" not in lines
        or expected not in lines
        or len(errors) != 1
        or errors[0].get("summary") != "Missing required argument"
        or '"length"' not in errors[0].get("detail", "")
    ):
        raise ValueError(f"ACAS failed the {engine} {version} random provider check")


def verify_bicep(rendered: list[str]) -> None:
    """Check sample 01's missing SKU and the configured lint severity."""
    summaries = [
        json.loads(text) for text in rendered if text.startswith('{"type":"bicep_diagnostics"')
    ]
    if rendered[:2] != [COMPLETED_TEXT, "Result: invalid"] or len(summaries) != 1:
        raise ValueError("ACAS did not return Bicep diagnostics")
    diagnostics = summaries[0]["diagnostics"]
    if not all(
        {"file": "files[0]", "rule": rule, "severity": severity} in diagnostics
        for rule, severity in (("BCP035", "warning"), ("no-unused-params", "error"))
    ):
        raise ValueError("ACAS failed the Bicep build and lint check")


async def probe(
    router: SandboxRouter, context: CallerContext, profile: str, image: str, identity: str
) -> str:
    """Require the workload's actual tool result without a model."""
    if profile == "bicep":
        store = InMemoryStore(
            {"main.bicep": (ROOT / "samples/01_acas_bicep/main.bicep").read_text("utf-8")}
        )
        [tool] = make_bicep_tools(
            router,
            cast("AgentFileStore", store),
            "check",
            context,
            image=image,
            image_id=identity,
            egress=Egress.CLOSED,
        )
        result = await tool.func(files=["main.bicep"])
        verify_bicep([str(item.text) for item in result])
        return "Bicep build and lint"
    if profile == "drawio":
        with tempfile.TemporaryDirectory() as output:
            [tool] = make_drawio_tools(
                router,
                "check",
                context,
                make_file_system_sink(Path(output), existing="refuse"),
                image=image,
            )
            result = await tool.func(xml=drawio_input(False))
            if [item.text for item in result][:2] != [COMPLETED_TEXT, "Result: created"]:
                raise ValueError("ACAS failed to create the editable draw.io diagram")
            geometry(
                (Path(output) / "diagram.drawio").read_bytes(), preserve=True, positioned=False
            )
        return "draw.io automatic layout"
    if profile not in ("terraform-random", "opentofu-random"):
        raise ValueError("Unsupported ACAS validation profile")
    engine: Literal["terraform", "opentofu"] = (
        "terraform" if profile == "terraform-random" else "opentofu"
    )
    pins = json.loads((ROOT / "images/terraform-sandbox/image.json").read_text("utf-8"))
    version = pins["engines"][engine]["version"]
    store = InMemoryStore(
        {"main.tf": (ROOT / "samples/20_terraform_validation/main.tf").read_text("utf-8")}
    )
    [tool] = make_terraform_tools(
        router,
        cast("AgentFileStore", store),
        "check",
        context,
        engine=engine,
        image=image,
        image_id=identity,
    )
    result = await tool.func(files=["main.tf"])
    verify_result([str(item.text) for item in result], engine, version)
    return f"{engine} {version}, sample 20 provider validation"


async def qualify_nonroot(
    config: AcasSandboxConfig, client: SandboxGroupClient, image: str, identity: str
) -> None:
    """Run the conformance fixture as its configured user in a guest-created directory."""
    backend = ObservedBackend(config, image, identity)
    key = SandboxKey(scope="acas-image-" + uuid.uuid4().hex, thread_id="check", agent_id="probe")
    spec = SandboxSpec(
        kind="e2e-nonroot",
        image=image,
        image_id=identity,
        work_dir=f"/tmp/{key.scope}/nested",  # nosec B108: unique directory inside the guest
        requires=frozenset({Capability.EXEC}),
    )
    try:
        try:
            guest = await backend.acquire(key, spec)
            result = await guest.exec(
                ["python3", "-I", "-c", python_nonroot.PROBE],
                working_directory=spec.work_dir,
                timeout=30,
            )
            if result.exit_code != 0:
                raise ValueError("ACAS non-root Python probe failed")
            python_nonroot.evidence(result.stdout)
        finally:
            if await backend.dispose(key) is not None:
                raise ValueError("ACAS non-root sandbox disposal failed")
            if backend.observed:
                await require_absent(client, backend.observed)
    finally:
        await backend.aclose()


async def qualify(profile: str, image: str) -> None:
    """Validate the selected snapshot and verify service-side cleanup before promotion."""
    config = AcasSandboxConfig(
        endpoint=os.environ["ACAS_SANDBOX_ENDPOINT"],
        subscription_id=os.environ["ACAS_SANDBOX_SUBSCRIPTION_ID"],
        resource_group=os.environ["ACAS_SANDBOX_RESOURCE_GROUP"],
        sandbox_group=os.environ["ACAS_SANDBOX_GROUP"],
    )
    async with (
        AzureCliCredential() as credential,
        SandboxGroupClient(
            endpoint=config.endpoint,
            subscription_id=config.subscription_id,
            resource_group=config.resource_group,
            sandbox_group=config.sandbox_group,
            credential=credential,
        ) as client,
    ):
        identity = await ensure_snapshot(client, config, image)
        if profile == "python-nonroot":
            await qualify_nonroot(config, client, image, identity)
            checked = "Python 3.14 as 10001:10001 and guest directory permissions"
        elif profile == "azure-diagrams":
            await qualify_diagram_acas.qualify_snapshot(config, client, image, identity)
            checked = "non-root Azure Diagrams PNGs and HTTPS denial"
        elif profile == "shell":
            await qualify_shell_acas.qualify_snapshot(
                {"cases": []}, config, client, image, identity
            )
            checked = "Bash and PowerShell analyzers"
        else:
            scope = "acas-image-" + uuid.uuid4().hex
            context = CallerContext(
                current_scope=lambda: scope,
                current_thread_id=lambda: "check",
                list_files=InMemoryStore.list,
            )
            backend = ObservedBackend(config, image, identity)
            router = SandboxRouter([backend], min_isolation=backend.isolation)
            try:
                checked = await probe(router, context, profile, image, identity)
                await require_absent(client, backend.observed)
            finally:
                try:
                    purge = await router.dispose_scope(scope, "check")
                    if purge.undisposed is not None or purge.disposed:
                        raise ValueError("ACAS per-call cleanup failed")
                finally:
                    await backend.aclose()
        if await snapshot_id(client, image) != identity:
            raise ValueError("ACAS snapshot changed during validation")
        print(f"Verified {checked} and disposal")


def main() -> None:
    """Export a candidate only after ACAS validation and a final catalogue check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--version", default="")
    args = parser.parse_args()
    variable = ACAS_PROFILE_ENV[args.profile]
    previous = os.environ[variable]
    initial = args.profile == "azure-diagrams" and not previous
    if not initial and (len(previous.splitlines()) != 1 or previous != previous.strip()):
        raise ValueError(f"Invalid live-verify setting for {variable}")
    selected = resolve(ROOT, revision(ROOT, "HEAD"), args.profile)
    image = selected["image"]
    print(json.dumps(selected, indent=2), flush=True)
    require_current(args.profile, image, args.version)
    asyncio.run(qualify(args.profile, image))
    require_current(args.profile, image, args.version)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"variable={variable}\nimage={image}\nprevious={previous}", file=output)


if __name__ == "__main__":
    main()
