"""Platform proposals must prove vendor availability and removal in every inherited image."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_container_release_image as runtime  # noqa: E402
import image_remediation_evidence as acquisition  # noqa: E402
import image_remediation_pr as publication  # noqa: E402
import plan_platform_remediation as planner  # noqa: E402
import platform_remediation as remediation  # noqa: E402
from bicep_source import policy  # noqa: E402
from container_release import read, scan_result, write  # noqa: E402
from test_go_remediation import AT, IMAGE, finding, retained  # noqa: E402
from test_image_remediation import BOT, SOURCE, URL, FakeGitHub  # noqa: E402
from test_image_remediation import app_key as app_key  # noqa: E402

pytestmark = pytest.mark.workflow


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "source"
    copy_checkout(ROOT, root)
    (root / "images/graphviz-sandbox/Dockerfile").write_text(
        f"FROM cgr.dev/chainguard/wolfi-base:latest@sha256:{'a' * 64}\nRUN apk upgrade --no-cache\n"
    )
    return root


def copy_checkout(source, root):
    for name in planner.inputs(source):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    path = root / planner.NUGET
    text = path.read_text()
    path.write_text(re.sub(r'(Include="MessagePack" Version=")[^"]+', r"\g<1>3.1.12", text))
    path = root / "images/antivirus-sandbox/Dockerfile"
    path.write_text(re.sub(r"clamav-scanner=[^\s]+", "clamav-scanner=1.4.6-r0", path.read_text()))


def dotnet():
    match = finding("/usr/local/bin/bicep", "MessagePack", "3.1.11", "3.1.13", "CVE-test")
    match["artifact"]["type"] = "dotnet"
    return match


def apk(name="glibc", installed="2.43-r0", fixed="2.43-r2", vendor="wolfi"):
    match = finding("/lib/apk/db/installed", name, installed, fixed, "CVE-apk")
    match["artifact"].update(type="apk", purl=f"pkg:apk/{vendor}/{name}@{installed}?arch=x86_64")
    return match


@pytest.mark.parametrize("installed", ["2.44-r14", "2.44-r16"])
def test_unpinned_checkout_survives_pinned_replay_source(tmp_path, monkeypatch, request, installed):
    source = tmp_path / "pinned-source"
    copy_checkout(ROOT, source)
    recipe = source / "images/graphviz-sandbox/Dockerfile"
    fixture = ROOT / "tests/fixtures/image_dependencies/platform-positive/Dockerfile"
    recipe.write_bytes(
        re.sub(rb"glibc-2\.44=[^\s]+", f"glibc-2.44={installed}".encode(), fixture.read_bytes())
    )
    pinned = recipe.read_bytes()
    monkeypatch.setattr(sys.modules[__name__], "ROOT", source)
    root = request.getfixturevalue("checkout")
    expected = planner.plan(root, [retained(tmp_path, [apk()], profile="graphviz")])
    assert expected["findings"][0]["status"] == "rebuild-required"
    assert remediation.vendor_requests(expected, "graphviz") == [
        (expected["findings"][0]["base"], "glibc", "2.43-r2", False)
    ]
    assert recipe.read_bytes() == pinned


@pytest.mark.parametrize(
    "installed,fixed",
    [("2.43-r0", "2.43-r13"), ("3.53.4-r0", "3.53.4-r2"), ("1.4.6-r0", "1.4.7-r0")],
)
def test_vendor_versions_preserve_two_and_three_component_families(installed, fixed):
    assert planner.target(installed, "apk", {"state": "fixed", "versions": [fixed]}) == fixed


def test_source_route_uses_native_manifest_and_covers_inherited_profiles(checkout, tmp_path):
    path = retained(tmp_path, [dotnet()], profile="bicep")
    plan = planner.plan(checkout, [path])
    assert plan["affectedProfiles"] == ["bicep", "bicep-avm", "bicep-docker-sbx"]
    assert plan["findings"][0]["publishedRoute"] == "upstream"
    assert plan["findings"][0]["route"] == "source"
    changes = planner.proposal(checkout, plan)
    assert set(changes) == {planner.NUGET}
    assert changes[planner.NUGET] == (checkout / planner.NUGET).read_bytes().replace(
        b"3.1.12", b"3.1.13"
    )
    assert planner.plan(checkout, [path, path]) == plan


@pytest.mark.parametrize(
    "mutation,status",
    [
        ("fixed", "source-pin-sufficient"),
        ("major", "no-compatible-fix"),
        ("minor", "no-compatible-fix"),
        ("none", "no-compatible-fix"),
        ("preview", "no-compatible-fix"),
        ("package", "unmapped-bicep-component"),
        ("path", "unmapped-bicep-component"),
        ("kind", "unsupported-component"),
        ("version", "unsupported-version"),
        ("upstream", "upstream-binary-upgrade-required"),
    ],
)
def test_bicep_never_invents_compatible_source_updates(
    checkout, tmp_path, monkeypatch, mutation, status
):
    match = dotnet()
    if mutation in {"fixed", "major", "minor", "preview", "none"}:
        match["vulnerability"]["fix"]["versions"] = {
            "fixed": ["3.1.12"],
            "major": ["4.0.0"],
            "minor": ["3.2.0"],
            "preview": ["3.1.13-beta"],
            "none": [],
        }[mutation]
    elif mutation == "package":
        match["artifact"]["name"] = "Unknown.Package"
    elif mutation == "path":
        match["artifact"]["locations"].append({"path": "/another/compiler"})
    elif mutation == "kind":
        match["artifact"]["type"] = "python"
    elif mutation == "version":
        match["artifact"]["version"] = "latest"
    else:
        monkeypatch.setitem(planner.BICEP_ROUTES, "bicep", "upstream")
    plan = planner.plan(checkout, [retained(tmp_path, [match], profile="bicep")])
    assert plan["findings"][0]["status"] == status
    assert not plan["updates"]
    assert not planner.proposal(checkout, plan)


@pytest.mark.parametrize("fixed", [None, "4.0.4-r0"])
def test_hyperlight_openssl_findings_are_planned_without_inventing_a_fix(checkout, tmp_path, fixed):
    match = apk("openssl-4.0", "4.0.3-r8", fixed or "4.0.3-r8")
    if fixed is None:
        match["vulnerability"]["fix"] = {"state": "unknown", "versions": []}
    expected = planner.plan(checkout, [retained(tmp_path, [match], profile="hyperlight-aks-probe")])
    row = expected["findings"][0]
    assert row["status"] == ("rebuild-required" if fixed else "no-compatible-fix")
    assert expected["affectedProfiles"] == (["hyperlight-aks-probe"] if fixed else [])
    assert planner.proposal(checkout, expected) == {}
    if fixed:
        assert remediation.vendor_requests(expected, "hyperlight-aks-probe") == [
            (planner.runtime_base(checkout, "hyperlight-aks-probe"), "openssl-4.0", fixed, False)
        ]


def test_apk_rebuild_uses_exact_vendor_base_without_fabricating_edit(checkout, tmp_path):
    paths = [
        retained(tmp_path, [apk()], profile=profile, name=profile)
        for profile in ("bicep", "bicep-avm", "terraform-avm")
    ]
    plan = planner.plan(checkout, paths)
    assert plan["affectedProfiles"] == sorted(
        {
            "bicep",
            "bicep-avm",
            "bicep-docker-sbx",
            "terraform-avm",
            "terraform-random",
            "opentofu-avm",
            "opentofu-random",
        }
    )
    assert {row["status"] for row in plan["findings"]} == {"rebuild-required"}
    assert len({row["base"] for row in plan["findings"]}) == 1
    assert not planner.proposal(checkout, plan)


@pytest.mark.parametrize("origin", ["bicep", "bicep-avm", "bicep-docker-sbx"])
def test_unpinned_apks_follow_the_observed_recipe_layer(checkout, tmp_path, origin):
    expected = planner.plan(checkout, [retained(tmp_path, [apk()], profile=origin)])
    profiles = [origin] if origin == "bicep-docker-sbx" else sorted(planner.BICEP_ROUTES)
    assert expected["affectedProfiles"] == profiles
    for profile in planner.BICEP_ROUTES:
        assert remediation.applies(expected["findings"][0], profile) == (profile in profiles)
        assert bool(remediation.vendor_requests(expected, profile)) == (profile in profiles)


def test_child_only_apk_does_not_block_a_shared_bicep_proposal(checkout, tmp_path):
    expected = planner.plan(
        checkout,
        [
            retained(tmp_path, [dotnet()], profile="bicep", name="parent"),
            retained(
                tmp_path,
                [apk("shadow", "4.19.0-r0", "4.19.0-r1")],
                profile="bicep-docker-sbx",
                name="child",
            ),
        ],
    )
    assert expected["affectedProfiles"] == sorted(planner.BICEP_ROUTES)
    assert set(planner.proposal(checkout, expected)) == {planner.NUGET}
    compiler = dotnet()["artifact"] | {"version": "3.1.13"}
    inventory = {"artifacts": [compiler]}
    for profile in ("bicep", "bicep-avm"):
        remediation.verify_packages(expected, inventory, profile)
        assert remediation.vendor_requests(expected, profile) == []
    with pytest.raises(ValueError, match="absent from the rebuilt inventory"):
        remediation.verify_packages(expected, inventory, "bicep-docker-sbx")
    inventory["artifacts"].append(apk("shadow", "4.19.0-r1", "4.19.0-r1")["artifact"])
    remediation.verify_packages(expected, inventory, "bicep-docker-sbx")


def test_parent_apk_pin_observed_in_child_still_qualifies_all_inherited_profiles(
    checkout, tmp_path
):
    path = checkout / planner.RUNTIME_RECIPES["bicep"]
    path.write_text(path.read_text().replace("libssl3", "libssl3=3.5.0-r0"))
    expected = planner.plan(
        checkout,
        [retained(tmp_path, [apk("libssl3", "3.5.0-r0", "3.5.0-r1")], profile="bicep-docker-sbx")],
    )
    assert expected["affectedProfiles"] == sorted(planner.BICEP_ROUTES)
    assert len(planner.proposal(checkout, expected)) == 1
    assert all(remediation.vendor_requests(expected, profile) for profile in planner.BICEP_ROUTES)


def test_terraform_openssl_floors_require_shared_baseline_inventory(
    checkout, tmp_path, monkeypatch
):
    profile = "terraform-random"
    recipe = planner.RUNTIME_RECIPES[profile]
    base = planner.runtime_base(checkout, profile)
    builder = "FROM scratch AS provider-build\nRUN apk upgrade --no-cache\n"
    (checkout / recipe).write_text(
        f"{builder}FROM {base} AS runtime\nRUN apk upgrade --no-cache && apk add --no-cache python-3.13\n"
    )
    names = ["openssl-4.0-libcrypto", "openssl-4.0-libssl"]
    matches = [apk(name, "4.0.3-r8", "4.0.4-r0") for name in names]
    for match in matches:
        match["artifact"]["id"] = match["artifact"]["name"]
    work = tmp_path / "work"
    directory = retained(work / "evidence", matches, profile=profile)
    expected = planner.plan(checkout, [directory])
    write(work / "plan.json", expected)
    write(work / "receipt.json", {"source": SOURCE, "directories": [directory.name]})
    monkeypatch.setattr(remediation, "git", lambda *_: SOURCE)
    baselines = tmp_path / "results"
    profiles = {"terraform-random", "terraform-avm", "opentofu-random", "opentofu-avm"}
    assert set(expected["affectedProfiles"]) == profiles
    for owner in profiles:
        baseline = retained(baselines, matches, profile=owner, name=f"baseline-{owner}")
        report, sbom = read(baseline / "grype.json"), read(baseline / "sbom.syft.json")
        write(baseline / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
        write(
            baseline / "build.json",
            {"source_commit": SOURCE, "profile": owner, "local_image_id": IMAGE},
        )
        write(
            baseline / "qualification.json",
            {
                "schemaVersion": 1,
                "source": SOURCE,
                "profile": owner,
                "variant": "baseline",
                "route": "upstream",
                "plan": planner.digest(work / "plan.json"),
                "inputs": expected["inputs"],
            },
        )
    refined, files = remediation.validate(checkout, work, baselines=baselines)
    assert {row["status"] for row in refined["findings"]} == {"update"}
    assert set(files) == {recipe}
    assert files[recipe].decode().split(f"FROM {base}")[0].splitlines() == builder.splitlines()
    for name in names:
        assert files[recipe].count(f"'{name}>=4.0.4-r0'".encode()) == 1
        raised = planner.apk_floor(files[recipe], refined["findings"][0]["base"], name, "4.0.5-r0")
        assert raised == files[recipe].replace(f"{name}>=4.0.4".encode(), f"{name}>=4.0.5".encode())
    sibling = baselines / "baseline-opentofu-avm"
    sbom = read(sibling / "sbom.syft.json")
    sbom["artifacts"] = sbom["artifacts"][:1]
    report = read(sibling / "grype.json")
    report["matches"] = report["matches"][:1]
    write(sibling / "sbom.syft.json", sbom)
    write(sibling / "grype.json", report)
    write(sibling / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
    _, files = remediation.validate(checkout, work, baselines=baselines)
    assert b"'openssl-4.0-libssl>=4.0.4-r0'" not in files[recipe]
    identity = read(sibling / "qualification.json")
    write(sibling / "qualification.json", identity | {"profile": profile})
    with pytest.raises(ValueError, match="another source, route or proposal"):
        remediation.validate(checkout, work, baselines=baselines)


@pytest.mark.parametrize(
    "recipe",
    [
        "FROM base AS seed\nFROM seed AS runtime\nRUN apk upgrade --no-cache\n",
        "FROM base\nRUN apk upgrade --no-cache\nFROM base\nRUN apk upgrade --no-cache\n",
        "FROM base\nRUN apk upgrade --no-cache && apk add --no-cache 'libssl>=4.0.5-r0'\n",
        "FROM base\nRUN apk upgrade --no-cache\n# 'libssl>=4.0.3-r0'\n",
    ],
)
def test_apk_floor_skips_ambiguous_stages_and_existing_constraints(recipe):
    assert planner.apk_floor(recipe.encode(), "base", "libssl", "4.0.4-r0") is None


def test_apk_pin_updates_every_build_consumed_occurrence(checkout, tmp_path):
    match = apk("clamav-scanner", "1.4.6-r0", "1.4.6-r1", "alpine")
    plan = planner.plan(checkout, [retained(tmp_path, [match], profile="antivirus")])
    assert plan["findings"][0]["status"] == "update"
    files = planner.proposal(checkout, plan)
    assert len(files) == 1
    raw = files["images/antivirus-sandbox/Dockerfile"]
    assert raw.count(b"clamav-scanner=1.4.6-r1") == 2
    assert b"clamav-scanner=1.4.6-r0" not in raw


def test_sufficient_apk_pin_qualifies_the_current_recipe_version(checkout, tmp_path, monkeypatch):
    path = checkout / "images/antivirus-sandbox/Dockerfile"
    path.write_text(path.read_text().replace("clamav-scanner=1.4.6-r0", "clamav-scanner=1.4.6-r2"))
    expected = planner.plan(
        checkout,
        [
            retained(
                tmp_path,
                [apk("clamav-scanner", "1.4.6-r0", "1.4.6-r1", "alpine")],
                profile="antivirus",
            )
        ],
    )
    row = expected["findings"][0]
    assert row["status"] == "source-pin-sufficient"
    assert row["target"] == "1.4.6-r2"
    assert not planner.proposal(checkout, expected)

    def run(command, **kwargs):
        assert command[-1] == "clamav-scanner=1.4.6-r2"
        return subprocess.CompletedProcess(command, 0, "verified:clamav-scanner=1.4.6-r2\n", "")

    monkeypatch.setattr(remediation.subprocess, "run", run)
    assert remediation.vendor_checks(expected, "antivirus")[0]["version"] == "1.4.6-r2"
    artifact = apk("clamav-scanner", "1.4.6-r2", "1.4.6-r2", "alpine")["artifact"]
    remediation.verify_packages(expected, {"artifacts": [artifact]}, "antivirus")
    artifact["version"] = "1.4.6-r1"
    with pytest.raises(ValueError, match="absent from the rebuilt inventory"):
        remediation.verify_packages(expected, {"artifacts": [artifact]}, "antivirus")


def test_candidate_pin_changes_do_not_change_fixture_baselines(checkout, tmp_path):
    paths = [
        retained(tmp_path, [dotnet()], profile="bicep", name="bicep"),
        retained(
            tmp_path,
            [apk("clamav-scanner", "1.4.6-r0", "1.4.6-r1", "alpine")],
            profile="antivirus",
            name="antivirus",
        ),
    ]
    plan = planner.plan(checkout, paths)
    for name, content in planner.proposal(checkout, plan).items():
        (checkout / name).write_bytes(content)
    copied = tmp_path / "candidate-fixture"
    copy_checkout(checkout, copied)
    replay = planner.plan(copied, paths)
    assert {row["status"] for row in replay["findings"]} == {"update"}
    assert replay["updates"] == plan["updates"]


@pytest.mark.parametrize("failure", [None, "render", "remove", "survivor", "inspect"])
def test_graphviz_runtime_requires_verified_cleanup(monkeypatch, tmp_path, failure):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if (command[1] == "rm" and failure == "remove") or (
            command[1] == "ps" and failure == "inspect"
        ):
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(
            command, 0, "container" if command[1] == "ps" and failure == "survivor" else ""
        )

    async def output(command):
        if failure == "render":
            raise ValueError("render failed")
        return b""

    monkeypatch.setattr(runtime.subprocess, "run", run)
    monkeypatch.setattr(runtime, "_smoke_output", output)
    if failure:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            runtime.check("graphviz", IMAGE, tmp_path)
    else:
        result = runtime.check("graphviz", IMAGE, tmp_path)
        assert result["passed"] is True
        assert result["containersRemaining"] == []
    create = commands[0]
    name = create[create.index("--name") + 1]
    assert ["docker", "rm", "--force", name] in commands
    if failure not in {"render", "remove"}:
        assert commands[-1] == ["docker", "ps", "--all", "--quiet", "--filter", f"name=^/{name}$"]


@pytest.mark.parametrize(
    "mutation,status",
    [
        ("vendor", "unmapped-vendor-package"),
        ("version", "unsupported-version"),
        ("family", "no-compatible-fix"),
        ("profile", "unsupported-vendor"),
    ],
)
def test_os_adapter_preserves_unmapped_and_unfixed_cases(checkout, tmp_path, mutation, status):
    match = apk()
    profile = "bicep"
    if mutation == "vendor":
        match["artifact"]["purl"] = "pkg:apk/unknown/glibc@2.43-r0"
    elif mutation == "version":
        match["artifact"]["version"] = "2.43_git20261105-r0"
    elif mutation == "family":
        match["vulnerability"]["fix"]["versions"] = ["2.44.0-r0"]
    else:
        profile = "egress-proxy"
    plan = planner.plan(checkout, [retained(tmp_path, [match], profile=profile)])
    assert plan["findings"][0]["status"] == status
    assert not plan["updates"] and not plan["affectedProfiles"]


@pytest.fixture
def qualified(checkout, tmp_path, monkeypatch):
    work = tmp_path / "work"
    path = retained(work / "evidence", [dotnet()], profile="bicep")
    expected = planner.plan(checkout, [path])
    write(work / "receipt.json", {"source": SOURCE, "directories": [path.name]})
    write(work / "plan.json", expected)
    monkeypatch.setattr(remediation, "git", lambda *_: SOURCE)
    files = planner.proposal(checkout, expected)
    results = tmp_path / "results"
    for variant in ("baseline", "candidate"):
        for profile in expected["affectedProfiles"]:
            directory = results / f"{variant}-{profile}"
            data = policy(checkout / planner.BICEP / "source.json")
            if variant == "candidate":
                data["packages"]["MessagePack"] = "3.1.13"
            packages = [
                {
                    "id": name,
                    "name": name,
                    "type": "dotnet",
                    "version": value,
                    "locations": [{"path": "/usr/local/bin/bicep"}],
                }
                for name, value in data["packages"].items()
            ]
            sbom = {
                "source": {"type": "image", "metadata": {"imageID": IMAGE}},
                "artifacts": packages,
            }
            report = read(path / "grype.json")
            report["matches"] = []
            if variant == "baseline":
                match = dotnet()
                match["artifact"] = next(item for item in packages if item["name"] == "MessagePack")
                report["matches"] = [match]
            write(directory / "sbom.syft.json", sbom)
            write(directory / "grype.json", report)
            write(directory / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
            write(
                directory / "runtime.json",
                {
                    "profile": profile,
                    "imageId": IMAGE,
                    "passed": True,
                    "sandboxesRemaining"
                    if profile == "bicep-docker-sbx"
                    else "containersRemaining": [],
                    "bicepAvm" if profile == "bicep-avm" else "bicep": {
                        "build": {"route": "source", **data}
                    },
                },
            )
            write(
                directory / "build.json",
                {"source_commit": SOURCE, "profile": profile, "local_image_id": IMAGE},
            )
            write(directory / "vendor.json", [])
            write(
                directory / "qualification.json",
                {
                    "schemaVersion": 1,
                    "source": SOURCE,
                    "profile": profile,
                    "variant": variant,
                    "route": "source",
                    "plan": planner.digest(work / "plan.json"),
                    "inputs": expected["inputs"]
                    | (planner.file_hashes(files) if variant == "candidate" else {}),
                },
            )
    return checkout, work, results


@pytest.mark.parametrize("command", ["acquire", "qualify"])
@pytest.mark.parametrize("actions", [False, True])
def test_cli_exposes_results_locally_and_appends_actions_outputs(
    qualified, tmp_path, monkeypatch, capsys, command, actions
):
    root, work, results = qualified
    output = tmp_path / "outputs"
    if actions:
        output.write_text("existing=kept\n")
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    else:
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(remediation, "ROOT", root)
    monkeypatch.setattr(remediation, "acquire", lambda *args, **kwargs: read(work / "plan.json"))
    monkeypatch.setattr(remediation, "current", lambda *_: None)
    monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [])
    monkeypatch.setattr(
        sys,
        "argv",
        ["platform-remediation", command, "--work", str(work), "--results", str(results)],
    )
    remediation.main()
    stdout = capsys.readouterr().out
    if actions:
        assert not stdout
    values = dict(
        line.split("=", 1) for line in (output.read_text() if actions else stdout).splitlines()
    )
    if actions:
        existing = values.pop("existing")
        assert existing == "kept"
    if command == "acquire":
        assert values["source"] == SOURCE
        assert json.loads(values["profiles"]) == sorted(planner.BICEP_ROUTES)
        assert read(work / "competing-pulls.json") == []
    else:
        assert values == {"ready": "true"}
        assert read(work / "qualified.json")["status"] == "ready"


@pytest.mark.parametrize("recover", [False, True])
@pytest.mark.parametrize("actions", [False, True])
@pytest.mark.parametrize("changing", [acquisition.EvidenceChanging, acquisition.HistoryAdvanced])
def test_platform_acquisition_retries_and_defers_without_downstream_work(
    tmp_path, monkeypatch, capsys, recover, actions, changing
):
    work, output, summary = (tmp_path / name for name in ("work", "output", "summary"))
    attempts = []
    sleeps = []
    conflicts = []

    def acquire(client, root, directory, **options):
        assert tuple(options["selected_profiles"]) == tuple(planner.RUNTIME_RECIPES)
        assert options["planner"] is planner.acquire_plan
        assert options["require_all_profiles"] is False
        attempts.append(directory)
        if len(attempts) < 3 or not recover:
            raise changing("Monitoring snapshot changed")
        write(directory / "receipt.json", {"source": SOURCE})
        result = {"updates": [], "findings": [], "affectedProfiles": ["bicep"]}
        write(directory / "plan.json", result)
        return result

    def competing(*args):
        conflicts.append(args)
        return []

    monkeypatch.setattr(acquisition, "acquire", acquire)
    monkeypatch.setattr(acquisition.time, "sleep", sleeps.append)
    monkeypatch.setattr(remediation, "competing_pulls", competing)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    if actions:
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    else:
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(sys, "argv", ["platform-remediation", "acquire", "--work", str(work)])
    remediation.main()
    stdout = capsys.readouterr().out
    values = dict(
        line.split("=", 1)
        for line in (output.read_text() if actions else stdout).splitlines()
        if "=" in line
    )
    assert sleeps == [30, 30] and len(set(attempts)) == 3
    assert len(conflicts) == int(recover)
    if recover:
        assert values == {"source": SOURCE, "profiles": '["bicep"]'}
        assert read(work / "receipt.json")["source"] == SOURCE
    else:
        assert values == {"status": "deferred", "profiles": "[]"}
        assert read(work / "acquisition.json")["status"] == "deferred"
        assert "retries automatically" in summary.read_text()
        assert not (work / "receipt.json").exists()
        assert not (work / "plan.json").exists()
    assert read(work / "attempts/1/deferred.json")["attempt"] == 1


@pytest.mark.parametrize("run_id", [None, "", "invalid", "0", "-1"])
def test_publish_requires_an_actions_run_before_qualification(
    tmp_path, monkeypatch, capsys, run_id
):
    if run_id is None:
        monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    else:
        monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setattr(remediation, "qualify", lambda *_: pytest.fail("qualification reached"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "platform-remediation",
            "publish",
            "--work",
            str(tmp_path),
            "--results",
            str(tmp_path / "results"),
            "--bot",
            BOT,
            "--artifact-id",
            "456",
        ],
    )
    with pytest.raises(SystemExit) as error:
        remediation.main()
    assert error.value.code == 2
    assert (
        "publish requires a positive GITHUB_RUN_ID from GitHub Actions" in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    "kind,cleanup",
    [
        ("bicep", "verified"),
        ("apk-pin", "verified"),
        ("hyperlight", "verified"),
        ("hyperlight", "inputs"),
        ("hyperlight", "scope"),
        ("apk-rebuild", "verified"),
        ("apk-floor", "verified"),
        ("apk-floor", "stale-candidate"),
        ("apk-vendor", "verified"),
        ("apk-vendor", "nullable-fix"),
        ("apk-vendor", "vendor-origin"),
        ("apk-vendor", "vendor-architecture"),
        ("apk-vendor", "vendor-missing"),
        ("apk-vendor", "vendor-null"),
        ("apk-vendor", "vendor-malformed"),
        ("apk-rebuild", "missing"),
        ("apk-rebuild", "null"),
        ("apk-rebuild", "survivor"),
    ],
)
def test_scan_worker_artifacts_require_complete_qualification(
    checkout, tmp_path, monkeypatch, kind, cleanup
):
    profile, match = {
        "bicep": ("bicep", dotnet()),
        "hyperlight": ("hyperlight-aks-probe", apk()),
        "apk-pin": ("antivirus", apk("clamav-scanner", "1.4.6-r0", "1.4.6-r1", "alpine")),
        "apk-rebuild": ("graphviz", apk()),
        "apk-floor": ("graphviz", apk()),
        "apk-vendor": ("graphviz", apk()),
    }[kind]
    work = tmp_path / "work"
    vendor = None
    if kind == "apk-vendor":
        from test_vendor_fix_evidence import feeds, stale_match

        vendor = feeds(monkeypatch, work / "vendor-security")
        match = stale_match()
    evidence = retained(work / "evidence", [match], profile=profile)
    expected = planner.plan(checkout, [evidence], vendor=vendor)
    write(work / "receipt.json", {"source": SOURCE, "directories": [evidence.name]})
    write(work / "plan.json", expected)
    monkeypatch.setattr(remediation, "git", lambda *_: SOURCE)
    monkeypatch.setenv("MAF_PROVIDER_BUILDS", "must-not-reach-platform-builds")
    monkeypatch.setenv("BICEP_ROUTE", "upstream")
    results = tmp_path / "results"
    images = []
    for variant in ("baseline", "candidate"):
        for profile in expected["affectedProfiles"]:
            worker = tmp_path / f"{variant}-{profile}"
            copy_checkout(checkout, worker)
            image = f"sha256:{len(images) + 1:064x}"
            images.append(image)
            calls = []

            def run(command, **kwargs):
                calls.append(command)
                if command[:2] == ["docker", "run"]:
                    assert variant == "candidate"
                    if kind == "apk-pin":
                        assert command[-1] == "clamav-scanner=1.4.6-r1"
                        package = command[-1]
                    else:
                        assert command[-1] == "glibc~2.43"
                        package = "glibc=2.43-r3"
                    return subprocess.CompletedProcess(command, 0, f"verified:{package}\n", "")
                if command[:2] == ["docker", "create"]:
                    assert profile == "graphviz"
                    assert command[command.index("--entrypoint") + 2] == image
                    return subprocess.CompletedProcess(command, 0, "container", "")
                if command[:2] in (["docker", "rm"], ["docker", "ps"]):
                    return subprocess.CompletedProcess(command, 0, "", "")
                if kind == "hyperlight":
                    assert command[:5] == [
                        "uv",
                        "run",
                        "--locked",
                        "python",
                        "scripts/build_hyperlight_aks_image.py",
                    ]
                    assert "--require-clean" not in command
                    assert command[-2:] == ["--tag", "maf-image-scan:target"]
                    context = Path(command[command.index("--output") + 1])
                    write(context / "build-inputs.json", {"Dockerfile": "retained context"})
                else:
                    assert command == ["bash", "scripts/build_scan_image.sh", profile]
                assert kwargs["cwd"] == worker
                assert kwargs["env"]["BICEP_ROUTE"] == ("source" if kind == "bicep" else "upstream")
                assert "MAF_PROVIDER_BUILDS" not in kwargs["env"]
                return subprocess.CompletedProcess(command, 0)

            def inspect(command, **kwargs):
                assert command == ["docker", "image", "inspect", "maf-image-scan:target"]
                return json.dumps([{"Id": image, "Os": "linux", "Architecture": "amd64"}])

            async def smoke_output(command):
                calls.append(command)
                assert command[:3] == ["docker", "start", "--attach"]
                return b""

            def runtime_check(selected, image_id, directory):
                assert (selected, image_id) == (profile, image)
                result = {"profile": selected, "imageId": image_id, "passed": True}
                result[
                    "sandboxesRemaining"
                    if selected == "bicep-docker-sbx"
                    else "containersRemaining"
                ] = []
                if kind == "bicep":
                    result["bicepAvm" if selected == "bicep-avm" else "bicep"] = {
                        "build": {
                            "route": "source",
                            **policy(worker / planner.BICEP / "source.json"),
                        }
                    }
                if kind == "hyperlight":
                    result.update(
                        kind="packaging",
                        hypervisorExecutionVerified=False,
                        liveDeploymentVerified=False,
                        result={
                            "build_inputs_sha256": remediation.digest(
                                directory / "hyperlight-build-inputs.json"
                            ).removeprefix("sha256:")
                        },
                    )
                return result

            def assess(directory, image_id, *, require_clean):
                assert image_id == image and require_clean is False
                if kind == "bicep":
                    packages = [
                        {
                            "id": name,
                            "name": name,
                            "type": "dotnet",
                            "version": value,
                            "locations": [{"path": "/usr/local/bin/bicep"}],
                        }
                        for name, value in policy(worker / planner.BICEP / "source.json")[
                            "packages"
                        ].items()
                    ]
                else:
                    if kind == "apk-pin":
                        pin = re.search(
                            r"clamav-scanner=([^\s]+)",
                            (worker / "images/antivirus-sandbox/Dockerfile").read_text(),
                        )
                        assert pin is not None
                        installed = pin[1]
                    elif kind == "apk-floor":
                        recipe = (worker / planner.RUNTIME_RECIPES[profile]).read_text()
                        has_floor = "'glibc>=2.43-r2'" in recipe
                        assert has_floor == (variant == "candidate")
                        installed = "2.43-r2" if has_floor and cleanup == "verified" else "2.43-r0"
                    else:
                        installed = "2.43-r2"
                    packages = [
                        apk(
                            match["artifact"]["name"],
                            installed,
                            vendor="alpine" if kind == "apk-pin" else "wolfi",
                        )["artifact"]
                    ]
                    if kind == "apk-vendor":
                        packages[0]["metadata"] = {
                            "originPackage": "glibc",
                            "architecture": "x86_64",
                        }
                sbom = {
                    "source": {"type": "image", "metadata": {"imageID": image_id}},
                    "artifacts": packages,
                }
                report = read(evidence / "grype.json")
                report["source"]["target"]["imageID"] = image_id
                report["matches"] = (
                    [match]
                    if kind == "apk-vendor"
                    or (kind == "apk-floor" and packages[0]["version"] == "2.43-r0")
                    or (variant == "baseline" and kind in {"bicep", "apk-pin"})
                    else []
                )
                if report["matches"]:
                    report["matches"][0]["artifact"] = next(
                        item for item in packages if item["name"] == match["artifact"]["name"]
                    )
                    if cleanup == "nullable-fix":
                        report["matches"][0]["vulnerability"]["fix"] = None
                write(directory / "sbom.syft.json", sbom)
                write(directory / "grype.json", report)
                write(directory / "assessment.json", scan_result(report, image_id, AT, sbom=sbom))

            monkeypatch.setattr(remediation.subprocess, "run", run)
            monkeypatch.setattr(remediation.subprocess, "check_output", inspect)
            if profile != "graphviz":
                monkeypatch.setattr(remediation, "check", runtime_check)
            monkeypatch.setattr(runtime, "_smoke_output", smoke_output)
            monkeypatch.setattr(remediation, "assess", assess)
            directory = results / f"{variant}-{profile}"
            remediation.scan(
                worker,
                work,
                profile,
                variant,
                directory,
                baselines=results if variant == "candidate" else None,
            )
            if profile == "graphviz":
                create, start, remove, remaining = calls[-4:]
                assert create[:2] == ["docker", "create"]
                name = create[create.index("--name") + 1]
                assert start == ["docker", "start", "--attach", name]
                assert remove == ["docker", "rm", "--force", name]
                assert remaining == [
                    "docker",
                    "ps",
                    "--all",
                    "--quiet",
                    "--filter",
                    f"name=^/{name}$",
                ]
                receipt = read(directory / "runtime.json")
                assert receipt["imageId"] == image
            elif kind == "hyperlight":
                assert calls[-1][0] == "uv"
            else:
                assert calls[-1] == ["bash", "scripts/build_scan_image.sh", profile]
            assert len(calls) == (
                1 + (kind != "bicep" and variant == "candidate") + 4 * (profile == "graphviz")
            )
    if kind == "hyperlight" and cleanup != "verified":
        directory = results / "candidate-hyperlight-aks-probe"
        if cleanup == "inputs":
            write(directory / "hyperlight-build-inputs.json", {"Dockerfile": "another context"})
        else:
            receipt = read(directory / "runtime.json")
            receipt["liveDeploymentVerified"] = True
            write(directory / "runtime.json", receipt)
        with pytest.raises(ValueError, match="Hyperlight packaging evidence"):
            remediation.qualify(checkout, work, results)
        return
    if cleanup.startswith("vendor-"):
        directory = results / "candidate-graphviz"
        sbom = read(directory / "sbom.syft.json")
        artifact = sbom["artifacts"][0]
        if cleanup == "vendor-missing":
            del artifact["metadata"]
        elif cleanup in {"vendor-null", "vendor-malformed"}:
            artifact["metadata"] = None if cleanup == "vendor-null" else "invalid"
        else:
            artifact["metadata"][
                "originPackage" if cleanup == "vendor-origin" else "architecture"
            ] = "other"
        write(directory / "sbom.syft.json", sbom)
        report = read(directory / "grype.json")
        report["matches"] = []
        write(directory / "grype.json", report)
        write(directory / "assessment.json", scan_result(report, images[-1], AT, sbom=sbom))
        with pytest.raises(ValueError, match="vendor advisory identity"):
            remediation.qualify(checkout, work, results)
        return
    if cleanup == "stale-candidate":
        report = remediation.qualify(checkout, work, results)
        assert report["status"] == "unresolved" and not report["replacementRequests"]
        return
    if cleanup not in {"verified", "nullable-fix"}:
        path = results / "candidate-graphviz/runtime.json"
        receipt = read(path)
        if cleanup == "missing":
            del receipt["containersRemaining"]
        else:
            receipt["containersRemaining"] = None if cleanup == "null" else ["survivor"]
        write(path, receipt)
        with pytest.raises(ValueError, match="Platform runtime qualification is incomplete"):
            remediation.qualify(checkout, work, results)
        return
    report = remediation.qualify(checkout, work, results)
    if kind == "apk-rebuild":
        path = results / "candidate-graphviz/vendor.json"
        (proof,) = read(path)
        assert (proof["target"], proof["version"]) == ("2.43-r2", "2.43-r3")
        for change in (
            {"target": "2.43-r1"},
            {"version": "2.43-r4"},
            {"version": "2.43-r1", "stdout": "verified:glibc=2.43-r1"},
        ):
            write(path, [proof | change])
            with pytest.raises(ValueError, match="Vendor"):
                remediation.qualify(checkout, work, results)
        write(path, [proof])
    assert report["status"] == (
        "release-needed" if kind in {"apk-rebuild", "apk-vendor", "hyperlight"} else "ready"
    )
    if kind in {"apk-rebuild", "apk-vendor", "hyperlight"}:
        (request,) = report["replacementRequests"]
        assert request["profile"] == (
            "hyperlight-aks-probe" if kind == "hyperlight" else "graphviz"
        )
        assert request["publishedVersion"] == "0.2.3"
        assert request["imageId"] == images[-1]
        assert request["fixes"] == [
            {
                "id": match["vulnerability"]["id"],
                "component": match["artifact"]["name"],
                "severity": match["vulnerability"]["severity"],
            }
        ]
    else:
        assert report["replacementRequests"] == []
    if kind == "apk-floor":

        def publish(_client, _receipt, qualified, files, _bot, _url):
            assert planner.file_hashes(files) == qualified["files"]
            assert b"'glibc>=2.43-r2'" in files[planner.RUNTIME_RECIPES[profile]]
            return {"status": "created", "url": URL}

        assert report["apkFloors"] == [
            {
                "profile": profile,
                "id": "CVE-apk",
                "component": "glibc",
                "path": planner.RUNTIME_RECIPES[profile],
                "apkFloor": "2.43-r2",
            }
        ]
        write(work / "qualified.json", report)
        monkeypatch.setattr(remediation, "ROOT", checkout)
        monkeypatch.setattr(remediation, "publish", publish)
        monkeypatch.setattr(remediation, "current", lambda *_: None)
        monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [])
        monkeypatch.setenv("GITHUB_RUN_ID", "123")
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "platform-remediation",
                "publish",
                "--work",
                str(work),
                "--results",
                str(results),
                "--bot",
                BOT,
                "--artifact-id",
                "9",
            ],
        )
        remediation.main()
        assert read(work / "publication.json") == {"status": "created", "url": URL}
    if kind in {"apk-rebuild", "hyperlight"}:
        monkeypatch.setattr(remediation, "ROOT", checkout)
        monkeypatch.setattr(remediation, "current", lambda *_, **__: None)
        monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [])
        monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
        args = ["--work", str(work), "--results", str(results)]
        monkeypatch.setattr(sys, "argv", ["platform-remediation", "qualify", *args])
        remediation.main()
        assert (tmp_path / "outputs").read_text().splitlines() == ["ready=true"]
        monkeypatch.setenv("GITHUB_RUN_ID", "123")
        monkeypatch.setattr(
            remediation, "publish_replacement", lambda *_: {"status": "created", "url": URL}
        )
        monkeypatch.setattr(
            sys,
            "argv",
            ["platform-remediation", "publish", *args, "--bot", BOT, "--artifact-id", "9"],
        )
        remediation.main()
        assert read(work / "publication.json") == {
            "status": "release-needed",
            "replacementRequests": {profile: {"status": "created", "url": URL}},
        }
    if kind == "apk-vendor":
        candidate = report["scans"][-1]
        assert candidate["targetedFindings"] == 1
        assert candidate["assessment"]["outcome"] == "vulnerable"
        assert candidate["vendorResolvedFindings"][0]["fixedVersion"] == "2.43-r2"
        assert read(results / "candidate-graphviz/grype.json")["matches"]
        directory = results / "candidate-graphviz"
        scan = read(directory / "grype.json")
        scan["matches"] = []
        write(directory / "grype.json", scan)
        write(
            directory / "assessment.json",
            scan_result(scan, images[-1], AT, sbom=read(directory / "sbom.syft.json")),
        )
        assert remediation.qualify(checkout, work, results)["status"] == "release-needed"
    assert [row["imageId"] for row in report["scans"]] == images
    assert planner.inputs(checkout) == expected["inputs"]


@pytest.mark.parametrize("failure", ["process", "verification"])
def test_scan_worker_stops_before_edits_or_build_on_vendor_failure(
    checkout, tmp_path, monkeypatch, failure
):
    work = tmp_path / "work"
    evidence = retained(
        work / "evidence",
        [apk("clamav-scanner", "1.4.6-r0", "1.4.6-r1", "alpine")],
        profile="antivirus",
    )
    expected = planner.plan(checkout, [evidence])
    write(work / "receipt.json", {"source": SOURCE, "directories": [evidence.name]})
    write(work / "plan.json", expected)
    monkeypatch.setattr(remediation, "git", lambda *_: SOURCE)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert command[:2] == ["docker", "run"]
        if failure == "process":
            raise subprocess.CalledProcessError(
                1, command, output="vendor stdout", stderr="offline"
            )
        return subprocess.CompletedProcess(command, 0, "missing package", "vendor diagnostic")

    monkeypatch.setattr(remediation.subprocess, "run", run)
    output = tmp_path / "candidate-antivirus"
    error = subprocess.CalledProcessError if failure == "process" else ValueError
    with pytest.raises(error):
        remediation.scan(checkout, work, "antivirus", "candidate", output)
    assert len(calls) == 1
    assert planner.inputs(checkout) == expected["inputs"]
    if failure == "process":
        assert read(output / "vendor-error.json") == {
            "outcome": "unavailable",
            "command": calls[0],
            "stdout": "vendor stdout",
            "stderr": "offline",
        }
    assert {path.name for path in output.iterdir()} == (
        {"vendor-error.json"} if failure == "process" else set()
    )


def test_complete_qualification_requires_all_inherited_profiles(qualified):
    report = remediation.qualify(*qualified)
    assert report["status"] == "ready"
    assert len(report["scans"]) == 6
    assert set(report["files"]) == {planner.NUGET}


@pytest.mark.parametrize(
    "mutation",
    ["source", "inputs", "route", "runtime", "missing", "inventory", "receipt", "scan", "vendor"],
)
def test_incomplete_or_contradictory_evidence_never_admits_pr(qualified, mutation):
    root, work, results = qualified
    directory = results / "candidate-bicep-avm"
    if mutation in {"source", "inputs", "route"}:
        path = directory / "qualification.json"
        data = read(path)
        data[mutation] = "different"
    elif mutation == "runtime":
        path = directory / "runtime.json"
        data = read(path)
        data["passed"] = False
    elif mutation == "missing":
        (directory / "grype.json").unlink()
        with pytest.raises(FileNotFoundError):
            remediation.qualify(root, work, results)
        return
    elif mutation == "inventory":
        path = directory / "sbom.syft.json"
        data = read(path)
        data["artifacts"] = []
    elif mutation == "receipt":
        path = directory / "runtime.json"
        data = read(path)
        data["bicepAvm"]["build"]["runtimeVersion"] = "99.0.0"
    elif mutation == "vendor":
        path = directory / "vendor.json"
        data = [{"base": "unexpected", "component": "glibc", "version": "2.43-r2"}]
    else:
        path = directory / "assessment.json"
        data = read(path)
        data["outcome"] = "unavailable"
    write(path, data)
    with pytest.raises(ValueError):
        remediation.qualify(root, work, results)


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize("profile", ["bicep", "bicep-avm", "bicep-docker-sbx"])
def test_targeted_findings_remain_blocking_even_if_ignored(qualified, ignored, profile):
    root, work, results = qualified
    directory = results / f"candidate-{profile}"
    sbom = read(directory / "sbom.syft.json")
    match = dotnet()
    match["artifact"] = next(item for item in sbom["artifacts"] if item["name"] == "MessagePack")
    report = read(directory / "grype.json")
    report["ignoredMatches" if ignored else "matches"] = [match]
    write(directory / "grype.json", report)
    if ignored:
        with pytest.raises(ValueError, match="filtered"):
            remediation.qualify(root, work, results)
        return
    write(directory / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
    assert remediation.qualify(root, work, results)["status"] == "unresolved"


def test_fresh_main_already_fixed_keeps_release_needed_without_empty_pr(qualified):
    root, work, results = qualified
    for directory in results.glob("baseline-*"):
        report = read(directory / "grype.json")
        report["matches"] = []
        write(directory / "grype.json", report)
        write(
            directory / "assessment.json",
            scan_result(report, IMAGE, AT, sbom=read(directory / "sbom.syft.json")),
        )
    result = remediation.qualify(root, work, results)
    assert result["status"] == "release-needed"
    assert (
        result["replacementRequests"] == []
    )  # The inventory still contains the vulnerable version.


@pytest.mark.parametrize("severity", ["High", "Critical", "Medium"])
def test_partial_rebuild_requires_a_fixed_published_finding(checkout, tmp_path, severity):
    fixed, remains = apk(), apk()
    remains["vulnerability"]["id"] = "CVE-remaining"
    expected = planner.plan(checkout, [retained(tmp_path, [fixed, remains], profile="graphviz")])
    rows = expected["findings"]
    next(row for row in rows if row["id"] == "CVE-apk")["severity"] = severity
    artifact = apk(installed="2.43-r2")["artifact"]
    assessment = {"findings": [{"id": "CVE-remaining", "severity": "Critical"}]}
    request = remediation.rebuild_request(
        expected["evidence"][0],
        rows,
        [remains],
        {"artifacts": [artifact]},
        assessment,
        IMAGE,
        "upstream",
    )
    if severity == "Medium":
        assert request is None
    else:
        assert request is not None
        assert request["fixes"] == [{"id": "CVE-apk", "component": "glibc", "severity": severity}]
        assert request["residual"] == {"High": 0, "Critical": 1}


@pytest.mark.parametrize("advanced", [False, True])
def test_replacement_pr_retries_one_added_request_and_skips_reserved_version(
    monkeypatch, tmp_path, advanced
):
    class Client(FakeGitHub):
        def request(self, endpoint, **kwargs):
            raw = super().request(endpoint, **kwargs)
            if "/compare/" in endpoint:
                compared = json.loads(raw)
                for item in compared["files"]:
                    item["status"] = "added"
                return json.dumps(compared).encode()
            return raw

    client = Client()
    request = {
        "profile": "antivirus",
        "publishedVersion": "0.1.8",
        "publishedDigest": IMAGE,
        "bicepRoute": "upstream",
        "imageId": IMAGE,
        "residual": {"High": 12, "Critical": 0},
        "fixes": [{"id": "CVE-fixed", "component": "libxml2", "severity": "High"}],
    }
    catalogue = {
        "current": {"antivirus": "antivirus/0.1.8"},
        "releases": {
            "antivirus/0.1.8": {"registryDigest": IMAGE},
            "antivirus/0.1.9": {"state": "abandoned"},
        },
    }
    monkeypatch.setattr(remediation, "PlatformGitHub", lambda paths: client)
    monkeypatch.setattr(remediation, "ROOT", tmp_path)
    monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [])
    monkeypatch.setattr(
        remediation,
        "History",
        lambda _: SimpleNamespace(head=lambda: SimpleNamespace(catalogue=catalogue)),
    )

    head = "b" * 40 if advanced else SOURCE
    client.commits[head] = client.commits[SOURCE]
    monkeypatch.setattr(
        remediation, "replacement_changes", lambda *_: ({"shell"}, {"docs/example.md"})
    )
    receipt = {
        "source": SOURCE,
        "images": acquisition.catalogue_images(catalogue, ["antivirus", "shell"]),
    }

    def fresh(client, scoped, *, unreserved, check_new_source):
        assert unreserved == "antivirus/0.1.10"
        assert scoped["source"] == SOURCE
        assert set(scoped["images"]) == {"antivirus"}
        assert scoped["monitorSelection"] == "catalogue"
        if head != SOURCE:
            check_new_source(head)
        return head

    monkeypatch.setattr(remediation, "current", fresh)
    for status in ("created", "unchanged"):
        result = remediation.publish_replacement(request, receipt, BOT, URL)
        assert result["status"] == status
    assert len(client.pulls) == 1
    assert "12 High and 0 Critical" in client.pulls[0]["body"]
    assert f"Rebuilt `{SOURCE}`" in client.pulls[0]["body"]
    assert publication.marker(client.pulls[0]["body"])["current"]["base"] == head
    assert URL in client.pulls[0]["body"]
    assert client.pulls[0]["head"]["ref"] == "bot/replacement-image/antivirus/0.1.8"
    assert client.head is not None
    (entry,) = client.trees[client.commits[client.head]["tree"]["sha"]]
    assert entry["path"] == "images/release-requests/antivirus/0.1.8.json"
    assert json.loads(client.blobs[entry["sha"]])["version"] == "0.1.10"
    merged = tmp_path / entry["path"]
    merged.parent.mkdir(parents=True)
    merged.write_bytes(client.blobs[entry["sha"]])
    assert remediation.publish_replacement(request, receipt, BOT, URL) == {
        "status": "already-requested",
        "version": "0.1.10",
    }


@pytest.fixture
def replacement_checkout(tmp_path):
    origin, worker = tmp_path / "origin", tmp_path / "worker"
    bundle = tmp_path / "origin.bundle"
    subprocess.run(["git", "init", "-q", str(origin)], check=True)
    shutil.copyfile(ROOT / "uv.lock", origin / "uv.lock")
    metadata = Path("packages/maf-sandbox-docker-sbx/pyproject.toml")
    (origin / metadata).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / metadata, origin / metadata)

    def commit(*names):
        for name in names:
            path = origin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("changed")
        subprocess.run(["git", "add", "."], cwd=origin, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-qm",
                "change",
            ],
            cwd=origin,
            check=True,
        )
        remediation.git(origin, "bundle", "create", str(bundle), "HEAD")
        return remediation.git(origin, "rev-parse", "HEAD").strip()

    source = commit("README.md")
    subprocess.run(["git", "init", "-q", str(worker)], check=True)
    remediation.git(worker, "remote", "add", "origin", str(bundle))
    remediation.git(worker, "fetch", "origin", source)
    remediation.git(worker, "checkout", "--detach", source)
    return worker, source, commit


def test_replacement_compares_profile_inputs_across_unrelated_merges(replacement_checkout):
    worker, source, commit = replacement_checkout
    head = commit(
        "packages/maf-compaction/tests/test_example.py",
        "packages/maf-sandbox-docker-sbx/src/backend.py",
    )
    profiles, _ = remediation.replacement_changes(worker, source, head)
    assert profiles == {"bicep-docker-sbx"}
    request_path = "images/release-requests/bicep/0.2.10.json"
    head = commit("images/bicep-sandbox/source.Dockerfile", request_path)
    profiles, paths = remediation.replacement_changes(worker, source, head)
    assert profiles == set(planner.BICEP_ROUTES)
    assert request_path in paths
    head = commit(".github/workflows/platform-image-remediation.yml")
    assert remediation.replacement_changes(worker, source, head)[0] == set(remediation.PROFILES)
    assert remediation.git(worker, "rev-parse", "HEAD").strip() == source


@pytest.mark.parametrize(
    "changed_path",
    [None, "images/bicep-sandbox/source.Dockerfile", "images/release-requests/bicep/0.2.9.json"],
    ids=["new-release", "compiler-input", "destination-request"],
)
def test_delivery_retries_only_the_stale_profile(
    replacement_checkout, monkeypatch, tmp_path, changed_path
):
    root, source, commit = replacement_checkout
    head = source
    work, results = tmp_path / "work", tmp_path / "results"
    profiles = ["bicep", "graphviz"]
    catalogue = {
        "current": {p: f"{p}/0.2.9" for p in profiles},
        "releases": {f"{p}/0.2.9": {"registryDigest": IMAGE} for p in profiles},
    }
    receipt = {
        "source": source,
        "images": acquisition.catalogue_images(catalogue, profiles),
        "acquiredAt": AT,
        "oldestAssessment": AT,
        "monitor": {"id": 123},
    }
    write(work / "receipt.json", receipt)
    if changed_path is None:
        catalogue["current"]["bicep"] = "bicep/0.2.10"
        catalogue["releases"]["bicep/0.2.10"] = {"registryDigest": "sha256:" + "f" * 64}
        with pytest.raises(acquisition.EvidenceChanging, match="first assessment"):
            acquisition.committed_monitor(acquisition.GitHub(), catalogue, ["bicep"])
    report = {
        "status": "release-needed",
        "files": {},
        "replacementRequests": [
            {
                "profile": p,
                "publishedVersion": "0.2.9",
                "publishedDigest": IMAGE,
                "bicepRoute": "source" if p == "bicep" else "upstream",
                "imageId": IMAGE,
                "residual": {"High": 0, "Critical": 0},
                "fixes": [{"id": "CVE-apk", "component": "glibc", "severity": "High"}],
            }
            for p in profiles
        ],
    }
    monkeypatch.setattr(acquisition, "now", lambda: AT)
    monkeypatch.setattr(
        acquisition,
        "History",
        lambda _: SimpleNamespace(head=lambda: SimpleNamespace(catalogue=catalogue)),
    )
    monkeypatch.setattr(acquisition, "committed_monitor", lambda *_: receipt["monitor"])
    monkeypatch.setattr(acquisition, "main_head", lambda _: head)
    monkeypatch.setattr(remediation, "History", acquisition.History)
    monkeypatch.setattr(remediation, "ROOT", root)
    monkeypatch.setattr(remediation, "qualify", lambda *_: report)
    clients = {p: FakeGitHub() for p in profiles}
    monkeypatch.setattr(
        remediation, "PlatformGitHub", lambda paths: clients[Path(next(iter(paths))).parent.name]
    )
    monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [])
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    for phase in ("qualify", "publish"):
        if phase == "publish":
            if changed_path is not None:
                head = commit(changed_path)
            for client in clients.values():
                client.commits[head] = client.commits[SOURCE]
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "platform-remediation",
                phase,
                "--work",
                str(work),
                "--results",
                str(results),
                "--bot",
                BOT,
                "--artifact-id",
                "1",
            ],
        )
        remediation.main()
    assert clients["bicep"].writes == []
    assert clients["bicep"].head is None
    assert clients["bicep"].pulls == []
    (pull,) = clients["graphviz"].pulls
    assert pull["head"]["ref"] == "bot/replacement-image/graphviz/0.2.9"
    assert clients["graphviz"].head is not None
    assert "ready=true" in output.read_text().splitlines()
    assert set(read(work / "publish-refresh.json")) == {"bicep"}
    assert output.read_text().splitlines()[-1] == 'refresh=["bicep"]'
    deliveries = read(work / "publication.json")["replacementRequests"]
    assert deliveries["bicep"]["status"] == "deferred"
    assert deliveries["graphviz"]["status"] == "created"


def test_targeted_retry_reacquires_only_its_profile_and_never_delivers_source_edits(
    qualified, monkeypatch
):
    root, work, results = qualified
    expected = read(work / "plan.json")
    assert set(expected["affectedProfiles"]) == set(planner.BICEP_ROUTES)
    monkeypatch.setenv("PLATFORM_REFRESH_PROFILE", "bicep")
    monkeypatch.setattr(remediation, "ROOT", root)
    monkeypatch.setattr(remediation, "acquire_plan", lambda *_: expected)

    def acquire(client, root, work, **options):
        assert options["selected_profiles"] == ["bicep"]
        assert options["use_catalogue_monitor"] is True
        scoped = options["planner"](root, [])
        assert scoped["affectedProfiles"] == ["bicep"]
        write(work / "plan.json", scoped)
        return scoped

    monkeypatch.setattr(remediation, "acquire", acquire)
    monkeypatch.setattr(sys, "argv", ["platform-remediation", "acquire", "--work", str(work)])
    remediation.main()
    # The unedited compiler still needs this source update. A one-profile retry cannot deliver it.
    for variant in ("baseline", "candidate"):
        scope = results / f"{variant}-bicep/qualification.json"
        write(scope, read(scope) | {"plan": remediation.digest(work / "plan.json")})
    output = work / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(
        sys,
        "argv",
        ["platform-remediation", "qualify", "--work", str(work), "--results", str(results)],
    )
    remediation.main()
    assert read(work / "qualified.json")["status"] == "ready"
    assert output.read_text().splitlines() == ["ready=false"]
    monkeypatch.delenv("PLATFORM_REFRESH_PROFILE")
    with pytest.raises(ValueError, match="differs from retained"):
        remediation.validate(root, work)


def test_vendor_probe_uses_signed_install_and_exact_pinned_base(checkout, tmp_path, monkeypatch):
    expected = planner.plan(checkout, [retained(tmp_path, [apk()], profile="graphviz")])
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(stdout="verified:glibc=2.43-r2\n", stderr="vendor receipt")

    monkeypatch.setattr(remediation.subprocess, "run", run)
    reports = remediation.vendor_checks(expected, "graphviz")
    assert reports[0]["version"] == "2.43-r2"
    assert "@sha256:" in reports[0]["base"]
    assert calls[0][0][-1] == "glibc~2.43"
    assert "--allow-untrusted" not in " ".join(calls[0][0])
    assert 'apk info -e "$name=$installed"' in " ".join(calls[0][0])
    assert calls[0][1]["check"] is True


def test_coupled_alpine_packages_resolve_together_above_advisory_minima(
    checkout, tmp_path, monkeypatch
):
    names = ["busybox", "busybox-binsh", "ssl_client"]
    matches = []
    for name in names:
        for revision in (33, 34):
            match = apk(name, "1.37.0-r32", f"1.37.0-r{revision}", "alpine")
            match["artifact"]["id"] = name
            match["vulnerability"]["id"] = f"CVE-{revision}"
            matches.append(match)
    expected = planner.plan(checkout, [retained(tmp_path, matches, profile="antivirus")])

    def run(command, **kwargs):
        assert command[command.index("vendor-package") + 1 :] == [f"{n}~1.37" for n in names]
        assert 'apk add --no-cache --upgrade "$@"' in command[command.index("-ec") + 1]
        stdout = "".join(f"verified:{n}=1.37.0-r35\n" for n in names)
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(remediation.subprocess, "run", run)
    reports = remediation.vendor_checks(expected, "antivirus")
    assert [(r["component"], r["target"], r["version"]) for r in reports] == [
        (name, "1.37.0-r34", "1.37.0-r35") for name in names
    ]


@pytest.mark.parametrize(
    "exact,installed",
    [
        (False, "1.37.0-r33"),
        (False, "1.38.0-r35"),
        (False, "1.37.0_rc1-r35"),
        (False, "1.37.0-r35\nverified:busybox=1.37.0-r34"),
        (True, "1.37.0-r35"),
    ],
)
def test_vendor_receipt_must_respect_the_recipe_constraint(exact, installed):
    request = remediation.VendorRequest("base", "busybox", "1.37.0-r34", exact)
    with pytest.raises(ValueError, match="requested version"):
        request.installed(f"verified:busybox={installed}", "")


def test_vendor_probe_failure_does_not_become_no_fix_or_clean(checkout, tmp_path, monkeypatch):
    expected = planner.plan(checkout, [retained(tmp_path, [apk()], profile="graphviz")])

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "docker")

    monkeypatch.setattr(remediation.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        remediation.vendor_checks(expected, "graphviz")


def test_multiple_findings_request_only_the_highest_required_vendor_fix(checkout, tmp_path):
    first, second = apk(fixed="2.43-r1"), apk(fixed="2.43-r2")
    second["vulnerability"]["id"] = "CVE-another"
    expected = planner.plan(checkout, [retained(tmp_path, [first, second], profile="bicep")])
    for profile in expected["affectedProfiles"]:
        requests = remediation.vendor_requests(expected, profile)
        assert len(requests) == 1
        assert requests[0][1:] == ("glibc", "2.43-r2", False)


def test_human_readable_apk_output_cannot_replace_exact_version_proof(
    checkout, tmp_path, monkeypatch
):
    expected = planner.plan(checkout, [retained(tmp_path, [apk()], profile="graphviz")])
    monkeypatch.setattr(
        remediation.subprocess,
        "run",
        lambda *_, **__: SimpleNamespace(
            stdout="glibc: GNU C Library\n", stderr="probe diagnostic"
        ),
    )
    with pytest.raises(ValueError, match="requested version") as error:
        remediation.vendor_checks(expected, "graphviz")
    assert "glibc=2.43-r2" in str(error.value)
    assert expected["findings"][0]["base"] in str(error.value)
    assert "glibc: GNU C Library" in str(error.value)
    assert "probe diagnostic" in str(error.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "graphql",
        f"repos/{remediation.REPOSITORY}/pulls",
        f"repos/{remediation.REPOSITORY}/pulls/123",
    ],
)
def test_new_competing_pr_prevents_branch_or_pr_write(monkeypatch, endpoint):
    monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [1234])
    client = remediation.PlatformGitHub({planner.NUGET})
    with pytest.raises(ValueError, match="1234"):
        client.request(endpoint, method="POST")


def test_unrelated_candidate_findings_remain_visible(qualified):
    root, work, results = qualified
    directory = results / "candidate-bicep"
    sbom = read(directory / "sbom.syft.json")
    report = read(directory / "grype.json")
    unrelated = apk()
    sbom["artifacts"].append(unrelated["artifact"])
    report["matches"] = [unrelated]
    write(directory / "sbom.syft.json", sbom)
    write(directory / "grype.json", report)
    write(directory / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
    qualified_report = remediation.qualify(root, work, results)
    assert qualified_report["status"] == "ready"
    candidate = next(
        item
        for item in qualified_report["scans"]
        if item["profile"] == "bicep" and item["variant"] == "candidate"
    )
    assert candidate["assessment"]["outcome"] == "vulnerable"


def test_unplanned_artifact_edit_is_rejected_before_any_source_write(qualified):
    root, work, _ = qualified
    expected = read(work / "plan.json")
    expected["updates"][0]["path"] = "../outside.json"
    write(work / "plan.json", expected)
    before = (root / planner.NUGET).read_bytes()
    with pytest.raises(ValueError, match="differs"):
        remediation.validate(root, work)
    assert (root / planner.NUGET).read_bytes() == before


@pytest.mark.parametrize("mutation", ["vendor", "location", "missing", "old"])
def test_candidate_vendor_inventory_cannot_substitute_another_component(
    checkout, tmp_path, mutation
):
    expected = planner.plan(checkout, [retained(tmp_path, [apk()], profile="graphviz")])
    artifact = apk(installed="2.43-r2")["artifact"]
    if mutation == "vendor":
        artifact["purl"] = artifact["purl"].replace("/wolfi/", "/unknown/")
    elif mutation == "location":
        artifact["locations"] = [{"path": "/unrelated/database"}]
    elif mutation == "old":
        artifact["version"] = "2.43-r0"
    inventory = {"artifacts": [] if mutation == "missing" else [artifact]}
    with pytest.raises(ValueError):
        remediation.verify_packages(expected, inventory, "graphviz")


def test_competing_native_manifest_prs_defer_automation():
    class Client(remediation.GitHub):
        def pages(self, endpoint):
            if endpoint.endswith("/files"):
                return [{"filename": planner.NUGET}]
            return [
                {
                    "number": 12,
                    "head": {
                        "ref": "dependabot/nuget/bicep",
                        "repo": {"full_name": remediation.REPOSITORY},
                    },
                }
            ]

    assert remediation.competing_pulls(Client(), {planner.NUGET}) == [12]
    assert remediation.competing_pulls(Client(), {"unrelated"}) == []


@pytest.mark.parametrize("orphan", [False, True])
@pytest.mark.parametrize(
    "path,template",
    [
        (planner.NUGET, '<PackageReference Include="MessagePack" Version="3.1.{}" />'),
        (planner.RUNTIME_RECIPES["antivirus"], "RUN apk add clamav-scanner=1.4.7-r{}"),
        (planner.RUNTIME_RECIPES["graphviz"], "RUN apk add 'glibc-2.44>=2.44-r{}'"),
        (planner.bundled.MANIFEST, "playwright==1.{}.0\n"),
        (
            planner.azmcp.MANIFEST,
            '{{"version":"4.0.0-beta.{0}","url":"'
            + planner.azmcp.ARCHIVE
            + '4.0.0-beta.{0}.tgz","sha512":"'
            + "a" * 128
            + '"}}',
        ),
        (
            planner.bundled.LOCK,
            "playwright==1.{}.0 \\\n    --hash=sha256:" + "a" * 64 + "\n",
        ),
    ],
    ids=["nuget", "apk-pin", "apk-floor", "playwright-manifest", "azmcp", "playwright-lock"],
)
def test_platform_delivery_defers_regressing_or_dropped_pins(monkeypatch, path, template, orphan):
    class Client(FakeGitHub):
        branch = remediation.PlatformGitHub.branch

    monkeypatch.setattr(publication, "current", lambda *_: None)
    client = Client()

    missing_base = "c" * 40
    newer_base = "d" * 40
    client.commits[newer_base] = {"tree": {"sha": "new-tree"}, "committer": {"date": AT}}

    def inherited(root, command, spec):
        assert root == ROOT and command == "show"
        if spec == f"{missing_base}:{path}":
            raise subprocess.CalledProcessError(128, ["git", command, spec])
        return {
            f"{SOURCE}:{path}": template.format(9),
            f"{newer_base}:{path}": template.format(12),
        }[spec]

    monkeypatch.setattr(publication, "git", inherited)

    def deliver(revision, source=SOURCE):
        files = (
            {path: template.format(revision).encode()}
            if revision
            else {planner.RUNTIME_RECIPES["azure-pricing"]: b"RUN apk add 'test>=1.2-r1'"}
        )
        report = {
            "kind": "platform",
            "source": source,
            "status": "ready",
            "scans": [],
            "files": planner.file_hashes(files),
        }
        return publication.publish(client, {"source": source}, report, files, BOT, URL)

    if orphan:
        client.fail_before = "pulls"
        with pytest.raises(OSError):
            deliver(10)
    else:
        assert deliver(10)["status"] == "created"
    writes = list(client.writes)
    for older, base in ((9, SOURCE), (None, SOURCE), (None, missing_base)):
        with pytest.raises(acquisition.EvidenceChanging, match="platform"):
            deliver(older, base)
        assert client.writes == writes
    assert deliver(11)["status"] == ("created" if orphan else "updated")
    assert deliver(11)["status"] == "unchanged"
    assert deliver(None, newer_base)["status"] == "updated"
    client.pulls[0].update(state="closed", merged_at=AT)
    assert deliver(13, newer_base)["status"] == "created"


def test_platform_branch_and_title_survive_create_retry_and_refresh(monkeypatch):
    class Client(FakeGitHub):
        branch = remediation.PlatformGitHub.branch
        title = remediation.PlatformGitHub.title

        def pages(self, endpoint):
            rows = super().pages(endpoint)
            if "matching-refs" in endpoint:
                for row in rows:
                    row["ref"] = f"refs/heads/{self.branch}"
            return rows

        def request(self, endpoint, **kwargs):
            result = super().request(endpoint, **kwargs)
            if endpoint.endswith("/pulls") and kwargs.get("method") == "POST":
                self.pulls[-1]["head"]["ref"] = self.branch
                result = json.dumps(self.pulls[-1]).encode()
            return result

    monkeypatch.setattr(publication, "current", lambda *_: None)
    client = Client()
    files = {planner.NUGET: b"first proposal"}
    report = {
        "status": "ready",
        "kind": "platform",
        "source": SOURCE,
        "scans": [],
        "files": planner.file_hashes(files),
    }

    def deliver():
        return publication.publish(client, {"source": SOURCE}, report, files, BOT, URL)

    assert deliver()["status"] == "created"
    assert deliver()["status"] == "unchanged"
    files[planner.NUGET] = b"second proposal"
    report["files"] = planner.file_hashes(files)
    assert deliver()["status"] == "updated"
    assert len(client.pulls) == 1
    assert client.pulls[0]["title"] == client.title
    assert "Refs #2514, #2517" in client.pulls[0]["body"]
    mutations = [data for endpoint, data in client.writes if endpoint == "graphql"]
    assert {item["variables"]["input"]["refUpdates"][0]["name"] for item in mutations} == {
        f"refs/heads/{client.branch}"
    }


def test_workflow_requires_qualification_before_token_and_retains_retry_evidence():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/platform-image-remediation.yml").read_text()
    )
    jobs = workflow["jobs"]
    qualify = jobs["qualify"]
    assert qualify["needs"] == ["acquire", "scan", "checks"]
    steps = qualify["steps"]
    order = {step["id"]: i for i, step in enumerate(steps) if "id" in step}
    assert order["qualify"] < order["retain"] < order["handoff"]
    retain = steps[order["retain"]]["with"]
    assert "github.run_attempt" in retain["name"] and "overwrite" not in retain
    publish = jobs["publish"]
    assert publish["needs"] == ["acquire", "qualify"]
    assert "PLATFORM_IMAGE_REMEDIATION_ENABLED" in publish["if"]
    assert publish["timeout-minutes"] == qualify["timeout-minutes"] == 60
    strategy = publish["strategy"]
    assert not strategy["fail-fast"] and strategy["max-parallel"] == 3
    assert "fromJSON(needs.qualify.outputs.targets)" in strategy["matrix"]["target"]
    assert all("permission-contents" not in step.get("with", {}) for step in steps)
    restore = [
        step["with"]["artifact-ids"]
        for step in publish["steps"]
        if "artifact-ids" in step.get("with", {})
    ]
    assert restore == [
        "${{ needs.qualify.outputs.evidence }}",
        "${{ needs.qualify.outputs.handoff }}",
    ]
    assert jobs["baseline"]["strategy"]["matrix"]["variant"] == ["baseline"]
    assert jobs["scan"]["strategy"]["matrix"]["variant"] == ["candidate"]
    assert all("baseline" in jobs[job]["needs"] for job in ("scan", "checks"))
    assert jobs["baseline"]["steps"] == jobs["scan"]["steps"]
    refresh = publish["steps"][-1]
    assert (
        "steps.deliver.outputs.refresh" in refresh["if"]
        and "!inputs.refresh_profile" in refresh["if"]
    )
    assert refresh["env"]["PROFILE"] == "${{ matrix.target }}"


@pytest.mark.parametrize("stale", [False, True])
def test_image_delivery_reads_one_qualified_request_and_defers_only_that_profile(
    tmp_path, monkeypatch, stale
):
    profile = "bicep"
    request = {"profile": profile}
    receipt = {"source": SOURCE}
    write(tmp_path / "receipt.json", receipt)
    write(tmp_path / "qualified.json", {"replacementRequests": [request, {"profile": "shell"}]})
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "platform-remediation",
            "publish",
            "--target",
            profile,
            "--artifact-id",
            "41",
            "--work",
            str(tmp_path),
            "--bot",
            BOT,
        ],
    )

    def revalidate(client, snapshot, selected):
        assert snapshot == receipt and selected == request
        if stale:
            raise acquisition.EvidenceChanging("new digest")

    def deliver(selected, snapshot, bot, evidence):
        assert selected == request and snapshot == receipt and bot == BOT
        assert evidence.endswith("/runs/123/artifacts/41")
        return {"status": "created"}

    monkeypatch.setattr(remediation, "replacement_base", revalidate)
    monkeypatch.setattr(remediation, "publish_replacement", deliver)
    remediation.main()
    expected = {"status": "deferred", "reason": "new digest"} if stale else {"status": "created"}
    assert read(tmp_path / "publication.json") == {"replacementRequests": {profile: expected}}
    assert output.read_text().strip() == f"refresh={str(stale).lower()}"


def test_platform_scanners_use_authenticated_release_assets():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/platform-image-remediation.yml").read_text()
    )
    scan = workflow["jobs"]["scan"]
    step = next(step for step in scan["steps"] if step.get("name") == "Install pinned scanners")
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    for job in ("scan", "checks"):
        assert workflow["jobs"][job]["if"] == "needs.acquire.outputs.profiles != '[]'"


@pytest.mark.parametrize(
    "error_type", [acquisition.EvidenceChanging, acquisition.HistoryAdvanced, ValueError]
)
def test_platform_retains_qualification_but_defers_changed_evidence(
    qualified, tmp_path, monkeypatch, error_type
):
    root, work, results = qualified
    expected = remediation.qualify(root, work, results)
    output = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(remediation, "ROOT", root)

    def changed(*_):
        raise error_type("snapshot changed")

    monkeypatch.setattr(remediation, "current", changed)
    monkeypatch.setattr(
        remediation, "competing_pulls", lambda *_: pytest.fail("delivery admission reached")
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["platform-remediation", "qualify", "--work", str(work), "--results", str(results)],
    )
    if error_type is ValueError:
        with pytest.raises(ValueError, match="snapshot changed"):
            remediation.main()
        assert not output.exists()
        assert not (work / "deferral.json").exists()
    else:
        remediation.main()
        assert dict(line.split("=", 1) for line in output.read_text().splitlines()) == {
            "ready": "false",
            "status": "deferred",
        }
        assert read(work / "qualified.json")["status"] == "deferred"
        assert read(work / "deferral.json")["phase"] == "qualify"
    assert read(work / "qualification.json") == expected
    assert len(list(results.glob("*/runtime.json"))) == 6


def test_platform_scope_cannot_drop_an_inherited_profile(qualified):
    root, work, results = qualified
    receipt = read(work / "receipt.json")
    receipt["images"] = {"bicep": None}
    write(work / "receipt.json", receipt)
    with pytest.raises(ValueError, match="scope differs from the plan"):
        remediation.qualify(root, work, results)


@pytest.mark.parametrize("error_type", [acquisition.EvidenceChanging, acquisition.HistoryAdvanced])
@pytest.mark.parametrize("fail_at", [1, 3])
def test_platform_delivery_records_freshness_deferrals(qualified, monkeypatch, error_type, fail_at):
    root, work, results = qualified
    report = remediation.qualify(root, work, results)
    write(work / "qualified.json", report)
    client = FakeGitHub()
    calls = []

    def changed(*_):
        calls.append(None)
        if len(calls) == fail_at:
            raise error_type("snapshot changed")

    monkeypatch.setattr(remediation, "ROOT", root)
    monkeypatch.setattr(remediation, "PlatformGitHub", lambda _: client)
    monkeypatch.setattr(remediation, "current", lambda *_: None)
    monkeypatch.setattr(remediation, "competing_pulls", lambda *_: [])
    monkeypatch.setattr(publication, "current", changed)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "platform-remediation",
            "publish",
            "--work",
            str(work),
            "--results",
            str(results),
            "--bot",
            BOT,
            "--artifact-id",
            "456",
        ],
    )
    remediation.main()
    assert read(work / "publication.json") == {
        "status": "deferred",
        "phase": "publish",
        "reason": "snapshot changed",
    }
    assert read(work / "qualified.json") == report
    assert not client.pulls
    assert bool(client.writes) == (fail_at == 3)


@pytest.mark.parametrize(
    "profile,local,upstream,origin",
    [
        ("graphviz", "maf-namespace-tools", "util-linux-misc", "util-linux"),
        ("bicep-docker-sbx", "maf-namespace-tools", "util-linux-misc", "util-linux"),
        ("terraform-avm", "maf-python-3.14", "python-3.14", "python-3.14"),
        ("shell", "maf-python-3.14", "python-3.14", "python-3.14"),
        ("python-nonroot", "maf-python-3.14", "python-3.14", "python-3.14"),
    ],
)
def test_reduced_apk_probe_and_candidate_identity(
    checkout, tmp_path, profile, local, upstream, origin
):
    recipe = planner.RUNTIME_RECIPES[profile]
    raw = (ROOT / recipe).read_text()
    pinned = profile in {"python-nonroot", "graphviz", "bicep-docker-sbx"}
    if profile == "python-nonroot":
        raw = re.sub(r"python-3\.14=\S+", "python-3.14=3.14.1-r0", raw)
    (checkout / recipe).write_bytes(raw.encode())
    if upstream == "python-3.14":
        installed, fixed = "3.14.1-r0", "3.14.1-r1"
    else:
        installed, fixed = "2.42.4-r3", "2.42.4-r4"
    match = apk(local, installed, fixed)
    meta = {"architecture": "x86_64", "originPackage": origin}
    match["artifact"]["metadata"] = meta
    plan = planner.plan(checkout, [retained(tmp_path, [match], profile=profile)])
    (row,) = plan["findings"]
    assert row["component"] == local
    assert remediation.vendor_requests(plan, profile) == [(row["base"], upstream, fixed, pinned)]
    assert "codeact-tools" not in plan["affectedProfiles"]
    assert "bicep" not in plan["affectedProfiles"]
    files = planner.proposal(checkout, plan)
    if upstream == "util-linux-misc":
        assert row["status"] == "source-pin-sufficient" and not files
    elif pinned:
        assert (
            files[recipe] == raw.replace(f"{upstream}={installed}", f"{upstream}={fixed}").encode()
        )
    else:
        assert not files
        remediation.qualify_apk_floors(checkout, tmp_path, tmp_path, plan, files)
        assert not files
    actual = apk(local, fixed)["artifact"] | {"metadata": meta}
    remediation.verify_package(row, {"artifacts": [actual]})
    for invalid in (
        match["artifact"],
        actual | {"name": upstream},
        actual | {"metadata": meta | {"originPackage": "other"}},
    ):
        with pytest.raises(ValueError):
            remediation.verify_package(row, {"artifacts": [invalid]})


@pytest.mark.parametrize(
    "profile, installed, origin, status",
    [
        ("shell", "3.14.11_git20261216-r0", "python-3.14", "unsupported-version"),
        ("shell", "3.14.1-r0", "other", "unmapped-vendor-package"),
        ("graphviz", "3.14.1-r0", "python-3.14", "unmapped-vendor-package"),
    ],
)
def test_unmapped_reduced_apk_cannot_queue_a_probe(
    checkout, tmp_path, profile, installed, origin, status
):
    match = apk("maf-python-3.14", installed, "3.14.12-r0")
    match["artifact"]["metadata"] = {"architecture": "x86_64", "originPackage": origin}
    plan = planner.plan(checkout, [retained(tmp_path, [match], profile=profile)])
    assert plan["findings"][0]["status"] == status
    assert not plan["updates"] and not plan["affectedProfiles"]
    assert not remediation.vendor_requests(plan, profile)


@pytest.mark.parametrize(
    "profile,package",
    [
        ("graphviz", "util-linux-misc"),
        ("bicep-docker-sbx", "util-linux-misc"),
        ("shell", "sqlite-libs"),
        ("document", "python-3.14-base"),
    ],
)
def test_retired_apks_require_manual_review(checkout, tmp_path, profile, package):
    plan = planner.plan(checkout, [retained(tmp_path, [apk(package)], profile=profile)])
    assert plan["findings"][0]["status"] == "manual-package-transition"
    assert not plan["affectedProfiles"]
    assert not remediation.vendor_requests(plan, profile)


@pytest.mark.parametrize(
    "package",
    ["sqlite-libs", "python-3.14", "python-3.14-base", "python-3.14-runtime", "jq", "oniguruma"],
)
def test_codeact_only_apks_do_not_target_shell(checkout, tmp_path, package):
    plan = planner.plan(checkout, [retained(tmp_path, [apk(package)], profile="codeact-tools")])
    assert plan["affectedProfiles"] == ["codeact-tools"]
    assert remediation.vendor_requests(plan, "codeact-tools")
    assert not remediation.vendor_requests(plan, "shell")
    remediation.verify_packages(plan, {"artifacts": []}, "shell")


@pytest.mark.parametrize("profile", ["graphviz", "bicep-docker-sbx"])
def test_namespace_source_revision_cannot_be_bumped_alone(checkout, tmp_path, profile):
    recipe = planner.RUNTIME_RECIPES[profile]
    shutil.copyfile(ROOT / recipe, checkout / recipe)
    match = apk("maf-namespace-tools", "2.42.4-r4", "2.42.4-r5")
    match["artifact"]["metadata"] = {"architecture": "x86_64", "originPackage": "util-linux"}
    plan = planner.plan(checkout, [retained(tmp_path, [match], profile=profile)])
    assert plan["findings"][0]["status"] == "manual-source-update"
    assert not plan["updates"] and not plan["affectedProfiles"]
    assert not remediation.vendor_requests(plan, profile)
