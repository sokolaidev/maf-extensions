"""Image selection must not hide dependency changes behind release metadata."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from changed_paths import runs_code_checks, runs_workflow_checks  # noqa: E402
from select_image_security import PROFILES, affected, changed_profiles, select  # noqa: E402

pytestmark = pytest.mark.workflow


def test_azure_diagram_recipe_and_sdk_select_their_own_profile():
    from image_profile_inputs import reported_inputs

    module = "packages/maf-sandbox-diagram/src/maf_sandbox_diagram"
    image = "images/azure-diagrams-sandbox"
    inputs = reported_inputs("azure-diagrams", None)
    shared = {"images/wolfi-runtime/package.sh", "images/wolfi-runtime/APKBUILD"}
    assert inputs == shared | {
        f"{image}/Dockerfile",
        f"{image}/Dockerfile.dockerignore",
        f"{image}/requirements.txt",
        f"{image}/DEJAVU-LICENSE",
        f"{module}/_graph.py",
        f"{module}/_runner.py",
        f"{module}/UPSTREAM-LICENSE",
    }
    for path in (inputs - shared) | {
        f"{module}/_tool.py",
        "scripts/check_azure_diagrams.py",
        "scripts/check_azure_diagrams_native.py",
    }:
        assert (ROOT / path).is_file()
        assert affected(path) == ("azure-diagrams",)
    assert affected(f"{image}/README.md") == ()
    for path in ("scripts/publish_acas_image.py", "scripts/qualify_diagram_acas.py"):
        assert affected(path) == ()
    assert "azure-diagrams" in select(ROOT, "schedule", "", "")[0]


def test_antivirus_runtime_and_image_select_offline_qualification():
    assert affected("packages/maf-sandbox-antivirus/src/maf_sandbox_antivirus/_guest.py") == (
        "antivirus",
    )
    assert affected("images/antivirus-sandbox/Dockerfile") == ("antivirus",)
    assert affected("scripts/antivirus_cdiff_check.py") == ("antivirus",)
    assert affected("tests/fixtures/antivirus/test-2.cdiff") == ("antivirus",)
    assert affected("tests/test_antivirus_qualification.py") == ("antivirus",)
    assert "antivirus" not in select(ROOT, "schedule", "", "")[0]


PACKAGE = "packages/maf-sandbox"
METADATA = '[project]\nname = "maf-sandbox"\nversion = "0.1.0"\ndependencies = []\n'
LOCK = """version = 1
[[package]]
name = "maf-sandbox"
version = "0.1.0"
source = { editable = "packages/maf-sandbox" }
[[package]]
name = "dependency"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }
wheels = [{url = "https://example.org/dependency.whl", hash = "sha256:original"}]
"""


def git(root, *args):
    return subprocess.check_output(
        ["git", *args], cwd=root, text=True, encoding="utf-8", stderr=subprocess.PIPE
    ).strip()


def commit(root, changes):
    for name, content in changes.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            path.unlink()
        else:
            path.write_text(content, encoding="utf-8")
    git(root, "add", ".")
    git(root, "-c", "core.hooksPath=", "commit", "--allow-empty", "-qm", "test")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.org")
    git(tmp_path, "config", "commit.gpgsign", "false")
    base = commit(tmp_path, {f"{PACKAGE}/pyproject.toml": METADATA, "uv.lock": LOCK})
    return tmp_path, base


@pytest.fixture
def bicep_builder(repository):
    root, _ = repository
    path = "scripts/build_bicep_image.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    before = source.replace('"bicep-docker-sbx"', '"sbx-bicep"')
    base = commit(root, {path: before})
    return root, base, path, source


@pytest.mark.parametrize("reverse", [False, True])
def test_bicep_profile_rename_selects_only_changed_membership(bicep_builder, reverse):
    root, base, path, source = bicep_builder
    head = commit(root, {path: source})
    if reverse:
        base, head = head, base
    assert changed_profiles(root, base, head, path) == ("bicep-docker-sbx",)
    assert select(root, "push", base, head)[0] == ["bicep-docker-sbx"]


@pytest.mark.parametrize("profile", ["bicep", "bicep-avm"])
@pytest.mark.parametrize("reverse", [False, True])
def test_bicep_profile_removal_remains_an_input_change(bicep_builder, profile, reverse):
    root, base, path, source = bicep_builder
    source = source.replace(f'"{profile}", ', "", 1)
    head = commit(root, {path: source})
    if reverse:
        base, head = head, base
    expected = affected(path) if profile == "bicep" else (profile, "bicep-docker-sbx")
    assert changed_profiles(root, base, head, path) == expected


@pytest.mark.parametrize(
    "validation",
    [
        'validate_route(route, "bicep-docker-sbx")',
        "validate_route(route, profile)",
        'validate_route(route, profile="bicep")',
        'validate_route(route, "bicep"); guard = validate_route',
    ],
)
def test_bicep_profile_edit_preserves_shared_route_dependencies(bicep_builder, validation):
    root, _, path, source = bicep_builder
    source = source.replace('validate_route(route, "bicep")', validation)
    base = commit(root, {path: source.replace('"bicep-docker-sbx"}', '"sbx-bicep"}')})
    head = commit(root, {path: source})
    assert changed_profiles(root, base, head, path) == affected(path)


@pytest.mark.parametrize(
    "mutation",
    [
        "command",
        "validation",
        "dynamic",
        "duplicate",
        "extra-use",
        "missing",
        "syntax",
        "invalid-member",
        "multiline",
        "alias",
    ],
)
def test_bicep_builder_uncertainty_keeps_all_bicep_profiles(bicep_builder, mutation):
    root, base, path, source = bicep_builder
    changes = {
        "command": source.replace('"--pull", ', ""),
        "validation": source.replace('route != "upstream"', 'route == "source"'),
        "dynamic": source.replace('"bicep-avm"', 'os.environ["PROFILE"]'),
        "duplicate": source.replace('"bicep-avm"', '"bicep-avm", "bicep-avm"'),
        "extra-use": source + "print(len(PROFILES))\n",
        "missing": None,
        "syntax": source + "invalid (\n",
        "invalid-member": source.replace('"bicep-avm"', '"bicep avm"'),
        "multiline": source.replace('"bicep-avm",', '"bicep-avm",\n'),
        "alias": source.replace("PROFILES =", "OTHER = PROFILES ="),
    }
    head = commit(root, {path: changes[mutation]})
    assert changed_profiles(root, base, head, path) == affected(path)


def test_bicep_profile_edit_with_unrecognized_existing_use_keeps_all_profiles(bicep_builder):
    root, _, path, source = bicep_builder
    source += "print(len(PROFILES))\n"
    base = commit(root, {path: source.replace('"bicep-docker-sbx"', '"sbx-bicep"')})
    head = commit(root, {path: source})
    assert changed_profiles(root, base, head, path) == affected(path)


def release_changes():
    return {
        f"{PACKAGE}/pyproject.toml": METADATA.replace('version = "0.1.0"', 'version = "0.1.1"'),
        "uv.lock": LOCK.replace('version = "0.1.0"', 'version = "0.1.1"'),
        f"{PACKAGE}/CHANGELOG.md": "# Changelog\nNew release\n",
        ".release-please-manifest.json": '{"packages/maf-sandbox": "0.1.1"}',
    }


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_version_only_release_skips_builds_on_pr_and_merge(repository, event):
    root, base = repository
    head = commit(root, release_changes())
    profiles, reason = select(root, event, base, head)
    assert profiles == []
    assert "no image build, scan or security evidence" in reason


@pytest.mark.parametrize(
    "mutation",
    ["requirement", "third-party-version", "hash", "url", "source", "unpaired-version"],
)
def test_release_metadata_cannot_hide_dependency_or_lock_changes(repository, mutation):
    root, base = repository
    changes = release_changes()
    if mutation == "requirement":
        changes[f"{PACKAGE}/pyproject.toml"] = changes[f"{PACKAGE}/pyproject.toml"].replace(
            "dependencies = []", 'dependencies = ["dependency>=2"]'
        )
    else:
        old, new = {
            "third-party-version": ('version = "1.0.0"', 'version = "2.0.0"'),
            "hash": ("sha256:original", "sha256:changed"),
            "url": ("example.org", "another.example.org"),
            "source": ('editable = "packages/maf-sandbox"', 'virtual = "packages/maf-sandbox"'),
            "unpaired-version": ('version = "0.1.1"', 'version = "0.1.2"'),
        }[mutation]
        changes["uv.lock"] = changes["uv.lock"].replace(old, new)
    head = commit(root, changes)
    assert select(root, "pull_request", base, head)[0] == list(PROFILES)


def test_workspace_lock_version_without_matching_metadata_is_not_ignored(repository):
    root, base = repository
    head = commit(root, {"uv.lock": LOCK.replace('version = "0.1.0"', 'version = "0.1.1"')})
    assert select(root, "pull_request", base, head)[0] == list(PROFILES)


def test_release_with_image_change_selects_that_image(repository):
    root, base = repository
    head = commit(root, release_changes() | {"images/drawio-export/Dockerfile": "FROM scratch"})
    assert select(root, "pull_request", base, head)[0] == ["drawio-export"]


@pytest.mark.parametrize(
    "path,expected",
    [
        ("images/bicep-sandbox/Dockerfile", ["bicep", "bicep-avm", "bicep-docker-sbx"]),
        ("images/sbx-template/Dockerfile", ["bicep-docker-sbx"]),
        ("images/bicep-docker-sbx/Dockerfile", ["bicep-docker-sbx"]),
        ("images/bicep-docker-sbx/README.md", []),
        ("scripts/bicep_docker_sbx_qualification.py", ["bicep-docker-sbx"]),
        (".github/actions/setup-sbx/action.yml", ["bicep-docker-sbx"]),
        (
            "packages/maf-sandbox-docker-sbx/src/maf_sandbox_docker_sbx/_backend.py",
            ["bicep-docker-sbx"],
        ),
        ("images/python-nonroot/Dockerfile", ["python-nonroot"]),
        ("scripts/python_nonroot.py", ["python-nonroot"]),
        ("images/graphviz-sandbox/Dockerfile", ["graphviz"]),
        ("images/drawio-sandbox/render.py", ["drawio"]),
        ("images/drawio-export/export.py", ["drawio-export"]),
        ("images/document-export/render.py", ["document-export"]),
        ("images/document-export/mermaid.json", ["document-export"]),
        (
            "images/terraform-sandbox/install.py",
            ["terraform-random", "opentofu-random", "terraform-avm", "opentofu-avm"],
        ),
        (
            ".github/actions/prepare-provider-cache/action.yml",
            ["terraform-random", "opentofu-random", "terraform-avm", "opentofu-avm"],
        ),
        ("images/hyperlight-sandbox/Dockerfile", ["hyperlight-aks-probe"]),
        ("samples/experimental/hyperlight-aks/probe.py", ["hyperlight-aks-probe"]),
        ("packages/maf-sandbox/src/maf_sandbox/router.py", ["hyperlight-aks-probe"]),
        (
            "packages/maf-sandbox-codeact/src/maf_sandbox_codeact/tool.py",
            ["codeact-tools", "hyperlight-aks-probe"],
        ),
        (
            "packages/maf-sandbox-hyperlight/src/maf_sandbox_hyperlight/worker.py",
            ["hyperlight-aks-probe"],
        ),
        ("packages/maf-sandbox-docker/src/maf_sandbox_docker/_proxy/Dockerfile", ["egress-proxy"]),
        ("LICENSE", ["egress-proxy", "bicep-docker-sbx"]),
        ("images/egress-proxy/Dockerfile", ["egress-proxy"]),
        ("images/egress-proxy/README.md", []),
        ("scripts/egress_proxy_qualification.py", ["egress-proxy"]),
        ("scripts/build_bicep_prepared_image.py", ["bicep-avm"]),
        ("scripts/bicep_avm_qualification.py", ["bicep-avm"]),
        ("scripts/bicep_qualification.py", ["bicep", "bicep-docker-sbx"]),
        ("scripts/drawio_qualification.py", ["drawio", "drawio-export"]),
        ("scripts/drawio_export_qualification.py", ["drawio-export"]),
        ("scripts/document_export_qualification.py", ["document-export"]),
        ("scripts/drawio_export_runtime.py", ["drawio-export"]),
        ("scripts/check_drawio_exports.py", ["drawio-export"]),
        ("scripts/check_drawio_renderer.py", ["drawio-export"]),
        ("scripts/check_drawio_docker.py", ["drawio", "drawio-export"]),
        ("images/drawio-sandbox/README.md", []),
        ("images/bicep-sandbox/BICEP.md", []),
        (
            "scripts/terraform_avm_qualification.py",
            ["terraform-avm", "opentofu-avm", "opentofu-random", "terraform-random"],
        ),
        ("scripts/build_scan_image.sh", list(PROFILES)),
        ("scripts/image_security_evidence.py", list(PROFILES)),
        ("scripts/select_image_security.py", []),
        ("tests/test_image_security_workflow.py", []),
        ("tests/test_select_image_security.py", []),
        ("scripts/new_builder.py", list(PROFILES)),
        ("images/new-image/Dockerfile", list(PROFILES)),
        ("uv.lock", list(PROFILES)),
        ("pyproject.toml", list(PROFILES)),
        (".dockerignore", list(PROFILES)),
        (".github/workflows/image-security.yml", list(PROFILES)),
        ("packages/maf-sandbox-wslc/pyproject.toml", list(PROFILES)),
        ("packages/maf-sandbox/tests/test_router.py", []),
        ("packages/maf-sandbox/CHANGELOG.md", []),
        ("packages/maf-sandbox-wslc/src/maf_sandbox_wslc/backend.py", []),
        ("docs/security/container-images.md", []),
    ],
)
def test_build_input_mapping(path, expected):
    assert list(affected(path)) == expected


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize("reverse", [False, True])
def test_core_python_changes_select_runtime_without_security_scan(repository, event, reverse):
    root, base = repository
    path = "packages/maf-sandbox/src/maf_sandbox/maf.py"
    head = commit(root, {path: "changed core behavior"})
    if reverse:
        base, head = head, base
    assert select(root, event, base, head)[0] == []
    assert select(root, event, base, head, runtime=True)[0] == ["hyperlight-aks-probe"]
    assert changed_profiles(root, base, head, path) == ("hyperlight-aks-probe",)


@pytest.mark.parametrize(
    "path,content,expected",
    [
        ("images/hyperlight-sandbox/Dockerfile", "FROM scratch", ["hyperlight-aks-probe"]),
        ("scripts/build_hyperlight_aks_image.py", "changed builder", ["hyperlight-aks-probe"]),
        ("images/graphviz-sandbox/Dockerfile", "FROM scratch", ["graphviz"]),
        ("packages/maf-sandbox/src/maf_sandbox/runtime.so", "binary", ["hyperlight-aks-probe"]),
        ("scripts/unknown_builder.py", "unknown", list(PROFILES)),
        ("uv.lock", LOCK.replace("sha256:original", "sha256:changed"), list(PROFILES)),
        (
            f"{PACKAGE}/pyproject.toml",
            METADATA.replace("dependencies = []", 'dependencies = ["dependency>=2"]'),
            list(PROFILES),
        ),
    ],
)
def test_core_changes_do_not_hide_other_security_inputs(repository, path, content, expected):
    root, base = repository
    head = commit(
        root,
        {"packages/maf-sandbox/src/maf_sandbox/maf.py": "changed", path: content},
    )
    assert select(root, "pull_request", base, head)[0] == expected


def test_core_only_cli_keeps_native_validation_selected(repository, tmp_path, monkeypatch):
    import select_image_security as selector

    root, base = repository
    head = commit(root, {"packages/maf-sandbox/src/maf_sandbox/maf.py": "changed"})
    output, summary = tmp_path / "output", tmp_path / "summary"
    monkeypatch.setattr(selector, "__file__", str(root / "scripts/select_image_security.py"))
    monkeypatch.setattr(
        sys, "argv", ["selector", "--event", "pull_request", "--base", base, "--head", head]
    )
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    selector.main()
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(values["profiles"]) == []
    assert values["scan"] == "false"
    assert values["hyperlight"] == "true"
    assert "runtime validation remains selected" in summary.read_text()
    assert "no image build, scan or security evidence" in summary.read_text()


@pytest.fixture
def shared_inputs(repository):
    root, _ = repository
    builder = (ROOT / "scripts/build_scan_image.sh").read_text()
    catalogue = json.loads((ROOT / "images/release-profiles.json").read_text())
    before, count = re.subn(r"  terraform-avm\)\n.*?    ;;\n", "", builder, flags=re.DOTALL)
    assert count == 1
    old_catalogue = catalogue | {
        "profiles": [p for p in catalogue["profiles"] if p != "terraform-avm"]
    }
    base = commit(
        root,
        {
            "scripts/build_scan_image.sh": before,
            "images/release-profiles.json": json.dumps(old_catalogue),
        },
    )
    head = commit(
        root,
        {
            "scripts/build_scan_image.sh": builder,
            "images/release-profiles.json": json.dumps(catalogue),
        },
    )
    return root, base, head, builder, catalogue


@pytest.mark.parametrize("reverse", [False, True])
def test_unrelated_profile_membership_and_build_branch_are_isolated(shared_inputs, reverse):
    root, base, head, _, _ = shared_inputs
    if reverse:
        base, head = head, base
    assert select(root, "push", base, head)[0] == ["terraform-avm"]


def test_changed_command_selects_its_profile(shared_inputs):
    root, _, base, builder, _ = shared_inputs
    path = "scripts/build_scan_image.sh"
    head = commit(
        root, {path: builder.replace("--base-image maf-image-scan:base", "--base-image new-base")}
    )
    assert changed_profiles(root, base, head, path) == ("bicep-avm",)


@pytest.mark.parametrize(
    "mutation",
    [
        "prefix",
        "suffix",
        "fallthrough",
        "nested",
        "quote",
        "substitution",
        "duplicate",
        "missing",
        "heredoc",
        "commented-heredoc",
        "provider-setup",
        "unknown-array",
    ],
)
def test_unknown_or_shared_shell_changes_keep_full_coverage(shared_inputs, mutation):
    root, _, base, builder, _ = shared_inputs
    path = "scripts/build_scan_image.sh"
    changed = {
        "prefix": builder.replace("set -euo pipefail", "set -eu"),
        "suffix": builder + "echo shared\n",
        "fallthrough": builder.replace("    ;;", "    ;&", 1),
        "nested": builder.replace("  bicep)", '  bicep)\n    case "$2" in'),
        "quote": builder.replace("  bicep)\n", '  bicep)\n    docker "unterminated\n'),
        "substitution": builder.replace("  bicep)\n", "  bicep)\n    docker $(echo command)\n"),
        "duplicate": builder.replace("  bicep-avm)", "  bicep)"),
        "missing": None,
        "heredoc": builder.replace("\nPY\n", "\nMISSING\n"),
        "commented-heredoc": builder.replace(" <<'PY'", " # <<'PY'"),
        "provider-setup": builder.replace("provider_args=(", "provider_args=(--pull "),
        "unknown-array": builder.replace("${provider_args[@]}", "${unknown_args[@]}"),
    }[mutation]
    head = commit(root, {path: changed})
    assert changed_profiles(root, base, head, path) == PROFILES


def test_heredoc_contents_cannot_be_mistaken_for_dispatcher_branches(shared_inputs):
    root, _, base, builder, _ = shared_inputs
    path = "scripts/build_scan_image.sh"
    fake_branch = "  bicep)\n    docker changed\n    ;;\n"
    head = commit(
        root, {path: builder.replace("\nimport json\n", "\n" + fake_branch + "import json\n")}
    )
    assert changed_profiles(root, base, head, path) == ("drawio-export",)


def test_unchanged_unknown_shared_shell_cannot_narrow_later_changes(shared_inputs):
    root, _, _, builder, _ = shared_inputs
    path = "scripts/build_scan_image.sh"
    source = builder + 'source "$0"\n'
    base = commit(root, {path: source})
    head = commit(
        root, {path: source.replace("--base-image maf-image-scan:base", "--base-image newer")}
    )
    assert changed_profiles(root, base, head, path) == PROFILES


@pytest.mark.parametrize(
    "mutation", ["platform", "registry", "schema", "unknown", "duplicate", "invalid", "missing"]
)
def test_unknown_or_shared_catalogue_changes_keep_full_coverage(shared_inputs, mutation):
    root, _, base, _, catalogue = shared_inputs
    path = "images/release-profiles.json"
    updates = {
        "platform": {"platform": "linux/arm64"},
        "registry": {"registryPrefix": "ghcr.io/other"},
        "schema": {"schemaVersion": 2},
        "unknown": {"buildArgs": {}},
        "duplicate": {"profiles": catalogue["profiles"] * 2},
        "invalid": {"profiles": "bicep-avm"},
        "missing": {},
    }[mutation]
    head = commit(root, {path: None if mutation == "missing" else json.dumps(catalogue | updates)})
    assert changed_profiles(root, base, head, path) == PROFILES


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize(
    "path",
    [
        "images/bicep-sandbox/README.md",
        "images/bicep-sandbox/AVM.md",
        "images/sbx-template/README.md",
        "images/graphviz-sandbox/README.md",
        "images/drawio-export/README.md",
        "images/terraform-sandbox/README.md",
        "images/terraform-sandbox/AVM.md",
        "images/hyperlight-sandbox/README.md",
    ],
)
def test_consumer_guide_changes_do_not_select_image_builds(repository, event, path):
    root, base = repository
    head = commit(root, {path: "Updated consumer instructions"})
    assert select(root, event, base, head)[0] == []


def test_consumer_guide_does_not_hide_image_or_unknown_document_changes(repository):
    root, base = repository
    head = commit(
        root,
        {
            "images/graphviz-sandbox/README.md": "Updated instructions",
            "images/graphviz-sandbox/Dockerfile": "FROM new-base",
            "images/drawio-export/assets/help.md": "Bundled help",
        },
    )
    assert select(root, "push", base, head)[0] == ["graphviz", "drawio-export"]
    assert affected("images/new-image/README.md") == PROFILES
    assert affected("images/graphviz-sandbox/assets/README.md") == ("graphviz",)
    assert affected("packages/maf-sandbox/README.md") == ("hyperlight-aks-probe",)


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_mxc_evidence_changes_do_not_select_image_builds(repository, event):
    root, base = repository
    head = commit(
        root,
        {
            "docs/sandbox/research/mxc-backend.md": "Updated qualification",
        },
    )
    profiles, reason = select(root, event, base, head)
    assert profiles == []
    assert "no image build, scan or security evidence" in reason


@pytest.mark.parametrize(
    "path,expected",
    [
        ("images/shell-sandbox/Dockerfile", ["codeact-tools", "shell"]),
        ("scripts/experiments/mxc_session_patch/driver.py", list(PROFILES)),
        ("scripts/experiments/mxc_session_patch/new-results.json", list(PROFILES)),
        ("scripts/experiments/mxc_session_patch/notes.md", list(PROFILES)),
        ("scripts/experiments/mxc_session_patch/nested/notes.md", list(PROFILES)),
        (".github/workflows/image-security.yml", list(PROFILES)),
    ],
)
def test_mxc_evidence_does_not_hide_build_or_unknown_inputs(repository, path, expected):
    root, base = repository
    head = commit(
        root,
        {
            "docs/sandbox/research/mxc-backend.md": "Updated evidence",
            path: "Updated input",
        },
    )
    assert select(root, "pull_request", base, head)[0] == expected


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize(
    "path",
    [
        "scripts/check_kind_release_images.py",
        "scripts/consumer_qualification.py",
        "scripts/qualify_kind_consumers.py",
        "scripts/pull_live_image.py",
        "scripts/select_image_security.py",
        "scripts/image_dependency_selection.py",
        "tests/test_image_dependency_selection.py",
        "tests/test_select_image_security.py",
        "tests/test_image_security_workflow.py",
    ],
)
def test_selection_tooling_changes_do_not_select_image_builds(repository, event, path):
    root, base = repository
    head = commit(root, {path: "Updated selection tooling"})
    assert runs_code_checks([path])
    assert runs_workflow_checks([path])
    profiles, reason = select(root, event, base, head)
    assert profiles == []
    assert "no image build, scan or security evidence" in reason


@pytest.mark.parametrize(
    "path,expected",
    [
        ("images/shell-sandbox/Dockerfile", ["codeact-tools", "shell"]),
        ("scripts/check_shell_image.py", ["shell"]),
        ("scripts/new_builder.py", list(PROFILES)),
        ("scripts/image_security_evidence.py", list(PROFILES)),
        (".github/workflows/image-security.yml", list(PROFILES)),
        (".dockerignore", list(PROFILES)),
    ],
)
def test_selection_tooling_does_not_hide_image_input_changes(repository, path, expected):
    root, base = repository
    head = commit(
        root,
        {
            "scripts/select_image_security.py": "Updated selector",
            "tests/test_select_image_security.py": "Updated selector tests",
            "tests/test_image_security_workflow.py": "Updated workflow tests",
            path: "Updated image input",
        },
    )
    assert select(root, "pull_request", base, head)[0] == expected


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_selection_tooling_changes_preserve_scheduled_and_manual_coverage(repository, event):
    root, base = repository
    head = commit(root, {"scripts/select_image_security.py": "Updated selector"})
    expected = [profile for profile in PROFILES if event != "schedule" or profile != "antivirus"]
    assert select(root, event, base, head)[0] == expected


def test_deleted_image_input_and_new_profile_both_select_scans(repository):
    root, _ = repository
    base = commit(root, {"images/drawio-export/old.py": "old"})
    head = commit(
        root, {"images/drawio-export/old.py": None, "images/graphviz-sandbox/new.py": "new"}
    )
    assert select(root, "push", base, head)[0] == ["graphviz", "drawio-export"]


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize("runtime", [False, True])
def test_scheduled_runs_do_not_rebuild_antivirus_seed(tmp_path, event, runtime):
    expected = [p for p in PROFILES if event != "schedule" or p != "antivirus"]
    assert select(tmp_path, event, "", "", runtime=runtime)[0] == expected


@pytest.mark.parametrize("base", ["", "0" * 40, "a" * 40, "--all"])
@pytest.mark.parametrize("runtime", [False, True])
def test_missing_or_invalid_comparison_selects_all_profiles(repository, base, runtime):
    root, head = repository
    assert select(root, "push", base, head, runtime=runtime)[0] == list(PROFILES)


def test_malformed_or_deleted_metadata_cannot_skip_scans(repository):
    root, base = repository
    for content in ("[project", None):
        head = commit(root, {f"{PACKAGE}/pyproject.toml": content})
        assert select(root, "pull_request", base, head)[0] == list(PROFILES)


def test_workflow_always_reports_selection_and_checks():
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-security.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert "pull_request" in triggers
    assert "push" not in triggers
    assert triggers["workflow_run"] == {
        "workflows": ["Daily image schedule"],
        "types": ["completed"],
        "branches": ["main"],
    }
    assert "workflow_dispatch" in triggers
    assert "github.event_name" in workflow["concurrency"]["group"]
    jobs = workflow["jobs"]
    selector = jobs["select"]
    assert "workflow_run.head_repository.full_name == github.repository" in selector["if"]
    assert ".github/workflows/daily-image-schedule.yml" in selector["if"]
    assert selector["steps"][0]["with"]["fetch-depth"] == 0
    selection = next(step for step in selector["steps"] if step.get("id") == "select")
    assert selection["env"]["BASE_SHA"] == (
        "${{ github.event.pull_request.base.sha || github.event.before }}"
    )
    assert selection["env"]["SELECTION_EVENT"] == (
        "${{ github.event_name == 'workflow_run' && 'schedule' || github.event_name }}"
    )
    assert selection["run"] == 'python3 scripts/select_image_security.py --event "$SELECTION_EVENT"'
    assert jobs["scan"]["needs"] == "select"
    assert "needs.select.outputs.scan == 'true'" in jobs["scan"]["if"]
    assert jobs["check"]["needs"] == ["select", "scan"]
    assert jobs["check"]["if"] == "always()"
    assert "event=workflow_run" in (ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="Production Bash check runs on Linux")
@pytest.mark.parametrize(
    "selection,required,result,success",
    [
        ("success", "true", "success", True),
        ("success", "false", "skipped", True),
        ("success", "true", "failure", False),
        ("success", "true", "cancelled", False),
        ("success", "true", "skipped", False),
        ("failure", "false", "skipped", False),
        ("cancelled", "", "skipped", False),
        ("success", "", "skipped", False),
    ],
)
def test_result_job_refuses_missing_or_failed_selected_scans(selection, required, result, success):
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-security.yml").read_text())
    command = workflow["jobs"]["check"]["steps"][0]["run"]
    process = subprocess.run(
        ["bash", "-e", "-c", command],
        env=os.environ
        | {
            "SELECTION": selection,
            "SCAN_REQUIRED": required,
            "SCAN_RESULT": result,
        },
        check=False,
    )
    assert (process.returncode == 0) is success


def test_selector_emits_matrix_and_scope_summary(tmp_path):
    output, summary = tmp_path / "output", tmp_path / "summary"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/select_image_security.py"), "--event", "schedule"],
        env=os.environ | {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)},
        check=True,
    )
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(values["profiles"]) == [p for p in PROFILES if p != "antivirus"]
    assert values["scan"] == "true"
    assert "signatures update separately" in summary.read_text()
    assert values["hyperlight"] == "true"


@pytest.mark.parametrize(
    "name,expected",
    [("ruff", []), ("python-pptx", ["document"]), ("pyyaml", list(PROFILES))],
)
def test_lock_comparison_selects_actual_consumers(repository, name, expected):
    root, _ = repository
    lock = (ROOT / "uv.lock").read_text("utf-8")
    base = commit(root, {"uv.lock": lock})
    changed, count = re.subn(
        rf'(\[\[package\]\]\nname = "{name}"\nversion = ")[^"]+',
        r"\g<1>999.0.0",
        lock,
    )
    assert count > 0
    head = commit(root, {"uv.lock": changed})
    assert select(root, "pull_request", base, head)[0] == expected


def test_unreadable_dependency_graph_keeps_full_coverage(repository):
    root, base = repository
    head = commit(root, {"uv.lock": LOCK.replace('name = "dependency"', 'name = "missing"')})
    assert select(root, "pull_request", base, head)[0] == list(PROFILES)
