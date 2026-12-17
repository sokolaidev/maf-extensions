"""Offline refusal and workflow tests for the opt-in Graphviz consumer qualification."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples/07_docker_diagram"
sys.path.insert(0, str(SAMPLE))
SPEC = importlib.util.spec_from_file_location("graphviz_qualification", SAMPLE / "qualify.py")
assert SPEC and SPEC.loader
qualification = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qualification)


def chunk(kind, value):
    return (
        struct.pack(">I", len(value)) + kind + value + struct.pack(">I", zlib.crc32(kind + value))
    )


def png(
    *,
    pixels=b"\0\xff\0\0",
    width=1,
    height=1,
    depth=8,
    color=2,
    compression=0,
    filtering=0,
    interlace=0,
):

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(
            b"IHDR",
            struct.pack(">IIBBBBB", width, height, depth, color, compression, filtering, interlace),
        )
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize(
    "damage",
    [
        lambda p: p[:33],
        lambda p: p[:-1],
        lambda p: p + b"junk",
        lambda p: p[:45] + bytes([p[45] ^ 1]) + p[46:],
    ],
)
def test_png_refuses_incomplete_or_corrupt_artifacts(damage):
    with pytest.raises(ValueError):
        qualification.png_details(damage(png()))


def test_png_records_verified_dimensions_and_digest():
    value = qualification.png_details(png())
    assert value["width"] == value["height"] == 1
    assert len(value["sha256"]) == 64


@pytest.mark.parametrize("fault", ["image", "network", "extra-network", "stopped", "missing"])
def test_engine_refuses_wrong_identity_or_network(fault):
    value = {
        "Config": {"Image": "selected", "User": "1000"},
        "Image": "config",
        "State": {"Running": True},
        "HostConfig": {"NetworkMode": "none", "ReadonlyRootfs": False, "CapDrop": ["ALL"]},
        "NetworkSettings": {"Networks": {"none": {}}},
    }
    if fault == "image":
        value["Image"] = "different"
    elif fault == "network":
        value["HostConfig"]["NetworkMode"] = "bridge"
    elif fault == "extra-network":
        value["NetworkSettings"]["Networks"]["bridge"] = {}
    elif fault == "stopped":
        value["State"]["Running"] = False
    engine = qualification.Engine.__new__(qualification.Engine)
    engine.owned = lambda _: [] if fault == "missing" else ["container"]
    engine.command = lambda *args: json.dumps([value])
    with pytest.raises(ValueError):
        engine.inspect("scope", "selected", "config")


def test_source_installs_cannot_claim_published_sdk(monkeypatch):
    package = SimpleNamespace(
        metadata={"Name": "maf-sandbox"},
        version="0.48.0",
        read_text=lambda _: '{"dir_info":{"editable":true}}',
    )
    monkeypatch.setattr(qualification, "distributions", lambda: [package])
    with pytest.raises(ValueError, match="published"):
        qualification.installed_packages()


@pytest.mark.parametrize(
    "fault", [None, "render-leftover", "timeout-leftover", "no-timeout", "external-network"]
)
def test_cleanup_recovery_cannot_turn_sdk_failure_into_success(tmp_path, monkeypatch, fault):
    policy = json.loads((ROOT / "tests/fixtures/graphviz-policy.json").read_text(encoding="utf-8"))
    image = f"{qualification.PREFIX}/graphviz@{policy['registryDigest']}"
    owned = []
    purged = []

    class Engine:
        context = "qualification"

        def command(self, *args, **kwargs):
            if args[0] == "version":
                return json.dumps({"Version": "test", "Os": "linux", "Arch": "amd64"})
            if args[0] == "image":
                return json.dumps([{"RepoDigests": [image], "Id": policy["imageId"]}])
            return ""

        def owned(self, _scope):
            return list(owned)

    class Sandbox:
        async def exec(self, command, **kwargs):
            if command[0] == "sh":
                return SimpleNamespace(
                    exit_code=0,
                    stdout="/bin/sleep\ninterface:lo:0x9\ninterface:tunl0:0x80\n"
                    + ("interface:eth0:0x1\n" if fault == "external-network" else ""),
                )
            if fault != "timeout-leftover":
                owned.clear()
            if fault != "no-timeout":
                raise TimeoutError
            return SimpleNamespace(exit_code=0, stdout="")

    class Router:
        def __init__(self, *args):
            self.observations = []

        async def acquire(self, *args):
            owned.append("container")
            self.observations.append({"containerId": "container"})
            return Sandbox()

        async def dispose_scope(self, *args):
            purged.extend(owned)
            owned.clear()

    def tools(router, agent, context, sink, **kwargs):
        async def render(dot):
            await router.acquire()
            valid = "ingest" in dot
            if fault != "render-leftover" or not valid:
                owned.clear()
            if valid:
                directory = tmp_path / "render"
                directory.mkdir()
                (directory / "diagram.png").write_bytes(png())
                return "artifact:diagram.png"
            return "dot could not render the diagram (exit 1): syntax error"

        return [render]

    monkeypatch.setattr(qualification, "Engine", Engine)
    monkeypatch.setattr(qualification, "ObservedRouter", Router)
    monkeypatch.setattr(qualification, "DockerSandboxBackend", lambda _: None)
    monkeypatch.setattr(qualification, "make_diagram_tools", tools)
    result = {}
    if fault:
        with pytest.raises(ValueError):
            asyncio.run(qualification.exercise(policy, tmp_path, result))
        if "leftover" in fault:
            assert purged == ["container"]
    else:
        asyncio.run(qualification.exercise(policy, tmp_path, result))
        assert all(check["passed"] for check in result["checks"].values())
    assert result["cleanup"]["containersRemaining"] == []


def test_failed_identity_never_reaches_docker_and_retains_failure(tmp_path, monkeypatch):
    output = tmp_path / "output"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "qualify",
            "--hardened-cli",
            "--policy",
            str(ROOT / "tests/fixtures/graphviz-policy.json"),
            "--evidence",
            str(tmp_path),
            "--output",
            str(output),
        ],
    )
    monkeypatch.setattr(qualification, "installed_packages", lambda: {})
    monkeypatch.setattr(qualification.subprocess, "check_output", lambda *a, **k: "source")

    def refuse(*args):
        raise ValueError("Untrusted release")

    monkeypatch.setattr(qualification, "verify_release", refuse)
    monkeypatch.setattr(qualification, "exercise", lambda *a: pytest.fail("Image code executed"))
    monkeypatch.setattr(qualification, "exercise_cli", lambda *a: pytest.fail("CLI image executed"))
    with pytest.raises(ValueError, match="Untrusted"):
        qualification.main()
    report = json.loads((output / "qualification.json").read_text())
    assert report["passed"] is False
    assert report["failureType"] == "ValueError"


def test_manual_workflow_installs_published_wheels_and_keeps_failure_evidence():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/graphviz-sdk-qualification.yml").read_text()
    )
    assert set(workflow.get("on", workflow.get(True))) == {"workflow_dispatch"}
    job = workflow["jobs"]["qualify"]
    assert "refs/heads/main" in job["if"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "uv sync" not in commands and "docker build" not in commands
    assert "uv run --isolated --no-project --python 3.12" in commands
    assert "--hardened-cli" in commands
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    assert 'resolve_branch_image.py graphviz --output "$RUNNER_TEMP/graphviz-release"' in commands
    assert '--policy "$RUNNER_TEMP/graphviz-release/policy.json"' in commands
    assert '--evidence "$RUNNER_TEMP/graphviz-release/evidence"' in commands
    source = (SAMPLE / "qualify.py").read_text(encoding="utf-8")
    assert "maf-sandbox==0.48.0" in source and "maf-sandbox-docker==0.27.0" in source
    upload = job["steps"][-1]
    assert upload["if"] == "always()" and upload["with"]["if-no-files-found"] == "error"


@pytest.mark.parametrize(
    "status", ["clean", "stale", "unavailable", "vulnerable", "no-longer-monitored"]
)
def test_monitoring_is_reported_separately_from_verified_identity(monkeypatch, status):
    verified = {"releaseIdentityVerified": True, "monitoringStatus": status}
    monkeypatch.setattr(
        qualification.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=json.dumps(verified)),
    )
    assert qualification.verify_release(Path("policy"), Path("evidence")) == verified


@pytest.mark.parametrize(
    "change",
    [
        {"pixels": b"\0"},
        {"pixels": b"\0\xff\0\0extra"},
        {"height": 2},
        {"pixels": b"\x05\xff\0\0"},
        {"depth": 16},
        {"color": 3},
        {"compression": 1},
        {"filtering": 1},
        {"interlace": 1},
        {"width": 16 * 1024 * 1024},
    ],
)
def test_png_refuses_invalid_or_unsupported_scanlines(change):
    with pytest.raises(ValueError):
        qualification.png_details(png(**change))


@pytest.mark.parametrize("color,channels", [(2, 3), (6, 4)])
@pytest.mark.parametrize("filter_byte", range(5))
def test_png_accepts_complete_rgb_and_rgba_scanlines(color, channels, filter_byte):
    row = bytes([filter_byte]) + bytes(2 * channels)
    details = qualification.png_details(png(width=2, height=3, color=color, pixels=row * 3))
    assert (details["width"], details["height"]) == (2, 3)


@pytest.mark.parametrize("layout", ["header-after-data", "unknown-critical", "separated-data"])
def test_png_refuses_invalid_chunk_layout(layout):
    original = png()
    signature, header, image_data, end = (
        original[:8],
        original[8:33],
        original[33:-12],
        original[-12:],
    )
    if layout == "header-after-data":
        malformed = signature + image_data + header + end
    elif layout == "unknown-critical":
        malformed = signature + header + chunk(b"ABCD", b"") + image_data + end
    else:
        malformed = (
            signature
            + header
            + image_data
            + chunk(b"tEXt", b"key\0value")
            + chunk(b"IDAT", b"")
            + end
        )
    with pytest.raises(ValueError):
        qualification.png_details(malformed)


@pytest.fixture
def cli_container(tmp_path):
    return {
        "Image": "config",
        "Config": {
            "Image": "selected",
            "User": "1000:1000",
            "Entrypoint": ["dot"],
            "Cmd": ["-Tpng", "/input/diagram.dot", "-o", "/output/diagram.png"],
            "Env": ["XDG_CACHE_HOME=/tmp/cache"],
        },
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "Privileged": False,
            "SecurityOpt": ["no-new-privileges"],
            "PidsLimit": 256,
            "Memory": 1024**3,
            "NanoCpus": 2_000_000_000,
            "AutoRemove": True,
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=64m"},
        },
        "NetworkSettings": {"Networks": {"none": {}}},
        "Mounts": [
            {
                "Destination": "/input",
                "Type": "bind",
                "Source": str(tmp_path / "cli-input"),
                "RW": False,
            },
            {
                "Destination": "/output",
                "Type": "bind",
                "Source": str(tmp_path / "cli-output"),
                "RW": True,
            },
        ],
    }


@pytest.mark.parametrize(
    ("section", "field", "bad"),
    [
        ("Config", "Image", "unselected"),
        ("Config", "User", "0:0"),
        ("Config", "Entrypoint", ["sh"]),
        ("Config", "Cmd", []),
        ("Config", "Env", []),
        ("HostConfig", "NetworkMode", "bridge"),
        ("NetworkSettings", "Networks", {"none": {}, "bridge": {}}),
        ("NetworkSettings", "Networks", {"bridge": {}}),
        ("HostConfig", "ReadonlyRootfs", False),
        ("HostConfig", "CapDrop", []),
        ("HostConfig", "CapAdd", ["NET_ADMIN"]),
        ("HostConfig", "Privileged", True),
        ("HostConfig", "SecurityOpt", []),
        ("HostConfig", "PidsLimit", 0),
        ("HostConfig", "Memory", 0),
        ("HostConfig", "NanoCpus", 0),
        ("HostConfig", "AutoRemove", False),
        ("HostConfig", "Tmpfs", {}),
    ],
)
def test_cli_refuses_weakened_controls(cli_container, tmp_path, section, field, bad):
    cli_container[section][field] = bad
    with pytest.raises(ValueError):
        qualification.check_cli_container(
            cli_container,
            "selected",
            "config",
            "1000:1000",
            tmp_path / "cli-input",
            tmp_path / "cli-output",
        )


@pytest.mark.parametrize("cap_add", [None, []])
@pytest.mark.parametrize("networks", [{}, {"none": {}}])
def test_cli_accepts_unprivileged_closed_prestart_settings(
    cli_container, tmp_path, cap_add, networks
):
    cli_container["HostConfig"]["CapAdd"] = cap_add
    cli_container["NetworkSettings"]["Networks"] = networks
    observed = qualification.check_cli_container(
        cli_container,
        "selected",
        "config",
        "1000:1000",
        tmp_path / "cli-input",
        tmp_path / "cli-output",
    )

    assert observed["networks"] == networks


@pytest.mark.parametrize("fault", ["writable-input", "wrong-source", "extra-mount", "duplicate"])
def test_cli_refuses_wrong_bind_mounts(cli_container, tmp_path, fault):
    if fault == "writable-input":
        cli_container["Mounts"][0]["RW"] = True
    elif fault == "wrong-source":
        cli_container["Mounts"][0]["Source"] = "/elsewhere"
    elif fault == "extra-mount":
        cli_container["Mounts"].append({"Destination": "/secrets"})
    else:
        cli_container["Mounts"].append(dict(cli_container["Mounts"][0]))
    with pytest.raises(ValueError):
        qualification.check_cli_container(
            cli_container,
            "selected",
            "config",
            "1000:1000",
            tmp_path / "cli-input",
            tmp_path / "cli-output",
        )


@pytest.mark.parametrize(
    "fault", [None, "timeout", "leftover", "bad-png", "cleanup-failure", "inspection-failure"]
)
def test_cli_cleanup_cannot_turn_failure_into_success(tmp_path, monkeypatch, cli_container, fault):
    policy = json.loads((ROOT / "tests/fixtures/graphviz-policy.json").read_text(encoding="utf-8"))
    image = f"{qualification.PREFIX}/graphviz@{policy['registryDigest']}"
    cli_container["Image"] = policy["imageId"]
    cli_container["Config"]["Image"] = image
    owned = []
    removed = []
    commands = []

    class Engine:
        def command(self, *args, **kwargs):
            commands.append(args)
            if args[0] == "image":
                return json.dumps([{"RepoDigests": [image], "Id": policy["imageId"]}])
            if args[0] == "create":
                owned.append("ours")
                assert "--rm" in args and args[args.index("--user") + 1] == "1000:1000"
                return "ours\n"
            if args[0] == "inspect":
                if fault == "inspection-failure":
                    raise RuntimeError("inspection unavailable")
                return json.dumps([cli_container])
            if args[0] == "start":
                assert args == ("start", "--attach", "ours") and kwargs["timeout"] == 30
                if fault in {"timeout", "cleanup-failure"}:
                    raise qualification.subprocess.TimeoutExpired("docker", 30)
                (tmp_path / "cli-output/diagram.png").write_bytes(
                    b"bad" if fault == "bad-png" else png()
                )
                if fault != "leftover":
                    owned.clear()
            if args[0] == "rm":
                assert args == ("rm", "--force", "ours")
                removed.append("ours")
                if fault != "cleanup-failure":
                    owned.clear()
            return ""

        def owned(self, scope):
            assert scope.startswith("graphviz-cli-")
            return list(owned)

    monkeypatch.setattr(qualification.sys, "platform", "linux")
    monkeypatch.setattr(qualification.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(qualification.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(qualification, "Engine", Engine)
    result = {}
    if fault:
        with pytest.raises((ValueError, RuntimeError, qualification.subprocess.TimeoutExpired)):
            qualification.exercise_cli(policy, tmp_path, result)
        assert result["hardenedCli"]["passed"] is False
    else:
        qualification.exercise_cli(policy, tmp_path, result)
        assert result["hardenedCli"]["passed"] is True
        assert result["hardenedCli"]["png"]["width"] == 1
    assert result["hardenedCli"]["containersRemaining"] == (
        ["ours"] if fault == "cleanup-failure" else []
    )
    if fault in {"timeout", "leftover", "cleanup-failure", "inspection-failure"}:
        assert removed == ["ours"]
    else:
        assert not removed
    if fault == "inspection-failure":
        assert not any(command[0] == "start" for command in commands)


@pytest.mark.parametrize("mode", ["sdk-only", "both", "sdk-fails", "cli-fails", "timeout-fails"])
def test_cli_is_optional_and_cannot_hide_failed_qualification(tmp_path, monkeypatch, mode):
    output = tmp_path / "output"
    arguments = [
        "qualify",
        "--policy",
        str(ROOT / "tests/fixtures/graphviz-policy.json"),
        "--evidence",
        str(tmp_path),
        "--output",
        str(output),
    ]
    if mode != "sdk-only":
        arguments.append("--hardened-cli")
    monkeypatch.setattr(sys, "argv", arguments)
    monkeypatch.setattr(qualification, "installed_packages", lambda: {})
    monkeypatch.setattr(qualification.subprocess, "check_output", lambda *a, **k: "source")
    monkeypatch.setattr(qualification, "verify_release", lambda *a: {})
    calls = []

    async def sdk(*args):
        calls.append("sdk")
        if mode == "sdk-fails":
            raise ValueError("SDK failed")

    def cli(*args, timeout_probe=False):
        calls.append("timeout" if timeout_probe else "cli")
        if mode == "cli-fails" or (mode == "timeout-fails" and timeout_probe):
            raise ValueError("CLI failed")

    monkeypatch.setattr(qualification, "exercise", sdk)
    monkeypatch.setattr(qualification, "exercise_cli", cli)
    if mode.endswith("fails"):
        with pytest.raises(ValueError, match="failed"):
            qualification.main()
    else:
        qualification.main()
    report = json.loads((output / "qualification.json").read_text(encoding="utf-8"))
    assert report["passed"] is (not mode.endswith("fails"))
    expected_calls = ["sdk"]
    if mode not in {"sdk-only", "sdk-fails"}:
        expected_calls.append("cli")
        if mode != "cli-fails":
            expected_calls.append("timeout")
    assert calls == expected_calls


@pytest.mark.parametrize(("platform", "uid"), [("win32", 1000), ("linux", 0)])
def test_cli_refuses_unsupported_host_before_docker(monkeypatch, tmp_path, platform, uid):
    monkeypatch.setattr(qualification.sys, "platform", platform)
    monkeypatch.setattr(qualification.os, "getuid", lambda: uid, raising=False)
    monkeypatch.setattr(qualification.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(qualification, "Engine", lambda: pytest.fail("Docker reached"))
    result = {}
    with pytest.raises(ValueError):
        qualification.exercise_cli({}, tmp_path, result)
    assert result["hardenedCli"]["passed"] is False


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "no-timeout",
        "wrong-error",
        "stopped",
        "missing",
        "output",
        "cleanup-failure",
        "slow-inspection",
        "slow-cleanup",
        "late-output",
        "inspection-failure",
        "create-failure",
    ],
)
def test_cli_timeout_requires_live_renderer_failure_and_cleanup(
    tmp_path, monkeypatch, cli_container, fault
):
    policy = json.loads((ROOT / "tests/fixtures/graphviz-policy.json").read_text(encoding="utf-8"))
    image = f"{qualification.PREFIX}/graphviz@{policy['registryDigest']}"
    cli_container["Image"] = policy["imageId"]
    cli_container["Config"]["Image"] = image
    cli_container["State"] = {"Running": True}
    for mount in cli_container["Mounts"]:
        mount["Source"] = str(tmp_path / ("cli-timeout" + mount["Destination"].replace("/", "-")))
    owned, removed, descriptors = [], [], []
    clock = [0.0]
    launched = [False]
    real_open = qualification.os.open

    def open_fifo(path, flags):
        descriptor = real_open(path, flags)
        descriptors.append(descriptor)
        return descriptor

    class Engine:
        def command(self, *args, **kwargs):
            if args[0] == "image":
                return json.dumps([{"RepoDigests": [image], "Id": policy["imageId"]}])
            if args[0] == "create":
                owned.append("ours")
                assert args[args.index("--entrypoint") + 1] == "dot"
                assert args[-5:] == (
                    image,
                    "-Tpng",
                    "/input/diagram.dot",
                    "-o",
                    "/output/diagram.png",
                )
                if fault == "create-failure":
                    raise RuntimeError("create response lost")
                return "ours\n"
            if args[0] == "inspect":
                if launched[0]:
                    if fault == "inspection-failure":
                        raise RuntimeError("state unavailable")
                    if fault == "slow-inspection":
                        clock[0] += 21
                    cli_container["State"]["Running"] = fault != "stopped"
                return json.dumps([cli_container])
            if args[0] == "start":
                assert args == ("start", "--attach", "ours") and kwargs["timeout"] == 2
                launched[0] = True
                clock[0] += 2
                if fault == "no-timeout":
                    return ""
                if fault == "wrong-error":
                    raise qualification.subprocess.CalledProcessError(1, "docker")
                if fault == "missing":
                    owned.clear()
                if fault == "output":
                    (tmp_path / "cli-timeout-output/diagram.png").write_bytes(png())
                raise qualification.subprocess.TimeoutExpired("docker", 2)
            if args[0] == "rm":
                assert args == ("rm", "--force", "ours")
                removed.append("ours")
                if fault == "slow-cleanup":
                    clock[0] += 21
                if fault == "late-output":
                    (tmp_path / "cli-timeout-output/diagram.png").write_bytes(png())
                if fault != "cleanup-failure":
                    owned.clear()
            return ""

        def owned(self, _scope):
            return list(owned)

    monkeypatch.setattr(qualification.sys, "platform", "linux")
    monkeypatch.setattr(qualification.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(qualification.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(
        qualification.os, "mkfifo", lambda path, mode: path.write_bytes(b""), raising=False
    )
    monkeypatch.setattr(qualification.os, "O_NONBLOCK", 0, raising=False)
    monkeypatch.setattr(qualification.os, "open", open_fifo)
    monkeypatch.setattr(qualification, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(qualification, "Engine", Engine)
    result = {}
    if fault:
        with pytest.raises((ValueError, RuntimeError, qualification.subprocess.CalledProcessError)):
            qualification.exercise_cli(policy, tmp_path, result, timeout_probe=True)
        assert result["hardenedCliTimeout"]["passed"] is False
    else:
        qualification.exercise_cli(policy, tmp_path, result, timeout_probe=True)
        report = result["hardenedCliTimeout"]
        assert report["passed"] and report["timedOut"] and report["outputAbsent"]
        assert report["failureType"] == report["expectedFailure"] == "TimeoutExpired"
        assert report["stateAtTimeout"]["Running"] is True
        assert report["totalSeconds"] == 2
    assert result["hardenedCliTimeout"]["containersRemaining"] == (
        ["ours"] if fault == "cleanup-failure" else []
    )
    assert removed == ([] if fault == "missing" else ["ours"])
    assert not (tmp_path / "cli-timeout-input/diagram.dot").exists()
    assert len(descriptors) == 1
    with pytest.raises(OSError):
        qualification.os.fstat(descriptors[0])
