"""Run a real OpenClaw Gateway against an installed Bicep MCP worker."""

# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

from _evidence import INVALID, check_turn, require
from _fork import REVISIONS, verified
from _provider import Provider
from _windows_job import Job
from _worker_restart import (
    INITIAL_PROMPT,
    INITIAL_RETRY_PROMPT,
    RESUME_PROMPT,
    WorkerRestart,
    check_container_events,
    fingerprint,
    runtime_suffix,
)

OPENCLAW = "2026.11.10"
WORKER_REQUIREMENTS = (
    "maf-sandbox==0.53.1",
    "maf-sandbox-bicep==0.25.1",
    "maf-sandbox-docker==0.30.6",
    "agent-framework-core==1.24.0",
    "mcp==2.2.0",
)
HERE = Path(__file__).resolve().parent
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MODEL_ENV = {"OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"}


def execute(command: list[str], root: Path, *, timeout: int = 1200) -> str:
    """Run setup with private diagnostics and a finite deadline."""
    with (root / "setup.log").open("a", encoding="utf-8") as log:
        result = subprocess.run(
            command,
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=log,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=FLAGS,
            env={key: value for key, value in os.environ.items() if key not in MODEL_ENV},
            check=True,
        )
    return result.stdout.strip()


def program(name: str) -> str:
    """Resolve a required host executable."""
    result = shutil.which(name)
    require(result, f"Install {name} and place it on PATH")
    assert result is not None
    return result


def free_port() -> int:
    """Choose an available loopback port; startup still checks the binding."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(
    port: int, path: str, token: str, body: dict[str, Any] | None = None
) -> tuple[int, bytes]:
    """Send a bounded authenticated request to a local sample service."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=300 if body else 2)
    try:
        connection.request(
            "POST" if body else "GET",
            path,
            json.dumps(body) if body else None,
            {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        payload = response.read(4 * 1024 * 1024 + 1)
        require(len(payload) <= 4 * 1024 * 1024, "Gateway response exceeds bounds")
        return response.status, payload
    finally:
        connection.close()


class Processes:
    """Own the Gateway and worker processes started by this sample."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.children: list[tuple[subprocess.Popen[bytes], TextIO]] = []
        self.jobs: dict[int, Job] = {}
        self.stopped = False

    def start(self, name: str, command: list[str], env: dict[str, str] | None = None) -> None:
        log = (self.root / (name + ".log")).open("w", encoding="utf-8")
        job = None
        child = None
        try:
            if os.name == "nt":
                job = Job()
                command = [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    (
                        "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:], "
                        "stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) "
                        "if sys.stdin.buffer.read(1)==b'1' else 1)"
                    ),
                    *command,
                ]
            child = subprocess.Popen(
                command,
                cwd=self.root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.PIPE if job else subprocess.DEVNULL,
                creationflags=FLAGS,
                start_new_session=os.name != "nt",
            )
            self.children.append((child, log))
            if job is not None:
                self.jobs[child.pid] = job
                job.assign(child.pid)
                assert child.stdin is not None
                child.stdin.write(b"1")
                child.stdin.close()
        except BaseException:
            if child is None:
                log.close()
                if job is not None:
                    job.close()
            raise

    def ready(self, port: int, path: str, token: str) -> None:
        end = time.monotonic() + 120
        while time.monotonic() < end:
            require(
                all(child.poll() is None for child, _ in self.children),
                "A sample process exited; inspect its private log",
            )
            try:
                if request(port, path, token)[0] == 200:
                    return
            except OSError:
                # The listener may not be bound yet; retain the delay between probes.
                pass
            time.sleep(0.25)
        raise RuntimeError("Readiness timed out; inspect private logs")

    def group_exists(self, child: subprocess.Popen[bytes]) -> bool:
        """Count the ownership unit, including descendants after the leader exits."""
        if os.name == "nt":
            return self.jobs[child.pid].active() != 0
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            return False
        return True

    def wait_empty(self, child: subprocess.Popen[bytes], timeout: float) -> bool:
        end = time.monotonic() + timeout
        while True:
            child.poll()
            if not self.group_exists(child):
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.05)

    def close(self) -> list[str]:
        errors = []
        self.stopped = False
        for child, log in reversed(self.children):
            try:
                if os.name == "nt":
                    self.jobs[child.pid].terminate()
                    # An assignment failure leaves only the gated wrapper outside the job.
                    if child.poll() is None:
                        child.kill()
                else:
                    try:
                        os.killpg(child.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass  # An empty ownership group is already settled.
                if not self.wait_empty(child, 30):
                    if os.name != "nt":
                        try:
                            os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass  # The group can settle between the probe and escalation.
                    require(self.wait_empty(child, 10), "Owned processes remain after termination")
                child.wait(timeout=10)
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                if child.stdin is not None:
                    try:
                        child.stdin.close()
                    except OSError as exc:
                        errors.append(type(exc).__name__)
                log.close()
                if os.name == "nt":
                    try:
                        self.jobs[child.pid].close()
                    except Exception as exc:
                        errors.append(type(exc).__name__)
        self.stopped = not errors and all(child.poll() is not None for child, _ in self.children)
        return errors


def gateway_environment(*, fork: bool) -> dict[str, str]:
    """The fork needs no runner credentials or model provider configuration."""
    if fork:
        return {"PATH": os.environ["PATH"], "SHELL": "/bin/bash"}
    return {
        k: v for k, v in os.environ.items() if not k.startswith("OPENCLAW_") and k not in MODEL_ENV
    }


def worker_environment() -> dict[str, str]:
    """Keep source-path overrides out of the installed console's imports."""
    return {
        **{
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("PYTHON") and key not in MODEL_ENV
        },
        "PYTHONNOUSERSITE": "1",
    }


def install(
    args: argparse.Namespace, root: Path, report: dict[str, Any]
) -> tuple[Path, Path, dict[str, Any]]:
    """Install the wheel outside the checkout and provision the pinned Gateway."""
    uv, node = program("uv"), program("node")
    environment = root / "worker"
    report["phase"] = "worker-environment"
    execute([uv, "venv", "--python", "3.13", str(environment)], root)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    report["phase"] = "worker-install"
    execute(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(python),
            str(args.wheel),
            *WORKER_REQUIREMENTS,
        ],
        root,
    )
    probe = """import hashlib,importlib.metadata as m,json,pathlib,sys
import maf_sandbox_mcp
p=pathlib.Path(maf_sandbox_mcp.__file__).resolve().parent
assert p.is_relative_to(pathlib.Path(sys.prefix).resolve())
for d in m.distributions():
 u=d.read_text('direct_url.json')
 if u:
  v=json.loads(u)
  assert not v.get('dir_info',{}).get('editable')
  assert d.metadata['Name']=='maf-sandbox-mcp', 'Unexpected source dependency'
print(json.dumps({'versions':{d.metadata['Name']:d.version for d in m.distributions()},
 'modules':{f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in p.glob('*.py')}}))
"""
    report["phase"] = "worker-identity"
    identity = json.loads(execute([str(python), "-I", "-B", "-c", probe], root))
    with zipfile.ZipFile(args.wheel) as wheel:
        expected = {
            Path(name).name: hashlib.sha256(wheel.read(name)).hexdigest()
            for name in wheel.namelist()
            if name.startswith("maf_sandbox_mcp/") and name.endswith(".py")
        }
    require(
        set(expected) == {"__init__.py", "server.py", "workload_service.py", "workload_http.py"},
        "Incomplete worker wheel",
    )
    require(identity["modules"] == expected, "Installed modules differ from the wheel")
    identity["wheel_sha256"] = hashlib.sha256(args.wheel.read_bytes()).hexdigest()
    claw = args.openclaw
    if args.fork:
        if claw is None:
            raise ValueError("--fork requires a prepared --openclaw directory")
        report["phase"] = "openclaw-build"
        report["openclaw_build"] = verified(claw, args.fork)
        report["openclaw"] = report["openclaw_build"]["version"]
        return python, claw, identity
    if claw is None:
        target = root / "openclaw"
        report["phase"] = "openclaw-install"
        execute(
            [
                program("npm.cmd" if os.name == "nt" else "npm"),
                "install",
                "--prefix",
                str(target),
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "openclaw@" + OPENCLAW,
            ],
            root,
        )
        claw = target / "node_modules/openclaw"
        report["phase"] = "openclaw-postinstall"
        execute([node, str(claw / "scripts/postinstall-bundled-plugins.mjs")], root)
    report["phase"] = "openclaw-version"
    require(
        json.loads((claw / "package.json").read_text(encoding="utf-8"))["version"] == OPENCLAW,
        "Use the pinned OpenClaw version; qualify upgrades separately",
    )
    return python, claw, identity


def configuration(
    root: Path,
    provider: Provider,
    worker_port: int,
    gateway_port: int,
    worker_token: str,
    gateway_token: str,
    *,
    fork: bool = False,
) -> dict[str, Any]:
    """Keep all model-visible authority in the single Bicep tool."""
    tools: dict[str, Any] = {"allow": ["bicep__bicep_validate"]}
    if fork:
        # Pin exposure even when the small MCP inventory fits the discovery budget.
        tools["toolSearch"] = False if provider.direct else {"mode": "directory"}
    return {
        "agents": {
            "defaults": {
                "workspace": str(root / "workspace"),
                "skipBootstrap": True,
                "model": {"primary": "sample/sample"},
            }
        },
        "mcp": {
            "servers": {
                "bicep": {
                    "url": f"http://127.0.0.1:{worker_port}/mcp",
                    "transport": "streamable-http",
                    "headers": {"Authorization": "Bearer " + worker_token},
                    "enabled": True,
                    "connectionTimeoutMs": 60000,
                    "requestTimeoutMs": 240000,
                }
            }
        },
        "gateway": {
            "controlUi": {"enabled": False},
            "mode": "local",
            "bind": "loopback",
            "port": gateway_port,
            "auth": {"mode": "token", "token": gateway_token},
            "http": {"endpoints": {"chatCompletions": {"enabled": True}}},
        },
        "plugins": {"enabled": False},
        "tools": tools,
        "discovery": {"mdns": {"mode": "off"}},
        "models": {
            "mode": "replace",
            "providers": {
                "sample": {
                    "api": "openai-completions",
                    "apiKey": provider.token,
                    "baseUrl": provider.url,
                    "models": [
                        {
                            "id": "sample",
                            "name": "Sample provider",
                            "contextWindow": 128000,
                            "maxTokens": 2048,
                            "input": ["text"],
                            "reasoning": False,
                        }
                    ],
                }
            },
        },
    }


def model_settings(mode: str) -> tuple[str, str, str]:
    """Read model credentials only for explicitly selected model mode."""
    if mode == "smoke":
        return "", "", ""
    base = os.environ.get("OPENAI_BASE_URL", "")
    model = os.environ.get("OPENAI_MODEL", "")
    key = os.environ.get("OPENAI_API_KEY", "")
    url = urlsplit(base)
    local = url.hostname in {"localhost", "127.0.0.1", "::1"}
    require(
        url.hostname
        and model
        and not url.username
        and not url.password
        and not url.query
        and not url.fragment,
        "Set OPENAI_BASE_URL and OPENAI_MODEL; keep credentials out of the URL",
    )
    require(
        url.scheme == "https" or (url.scheme == "http" and local),
        "Remote model endpoints require HTTPS",
    )
    require(key or local, "Set OPENAI_API_KEY for the selected remote provider")
    return base, model, key or "local"


def capture_container_events(docker: str, root: Path, scope: str, start: float) -> list[Any]:
    """Retain owner-scoped events independently of compiler-result acceptance."""
    raw = execute(
        [
            docker,
            "events",
            "--since",
            str(start),
            "--until",
            str(time.time()),
            "--filter",
            "label=maf-sandbox.scope=" + scope,
            "--format",
            "{{json .}}",
        ],
        root,
        timeout=30,
    )
    (root / "docker-events.jsonl").write_text(raw, encoding="utf-8")
    return [json.loads(line) for line in raw.splitlines()]


def select_scripted_retry(root: Path, timing: str) -> None:
    """Wait for the selected notification ordering before issuing a fresh tool request."""
    wire = root / "wire.log"
    if timing != "immediate":
        held = timing == "earlyrepeat"
        marker = "notification held" if held else "GET headers 404 - 1"
        deadline = time.monotonic() + 15
        while marker not in (trace := wire.read_text(encoding="utf-8")):
            require(time.monotonic() < deadline, "Missing notification ordering evidence")
            time.sleep(0.01)
        if held:
            require(
                not any(
                    f"notification {end}" in trace for end in ("closed", "released", "timeout")
                ),
                "Notification hold ended before retry",
            )
    with wire.open("a", encoding="utf-8") as output:
        output.write(f"{time.time_ns() // 1_000_000} scripted retry selected\n")


def run(args: argparse.Namespace) -> dict[str, Any]:
    """Execute the selected turns and retain a report even when acceptance fails."""
    operator_resume = getattr(args, "operator_resume", False)
    scripted = getattr(args, "scripted_retry", None)
    if scripted:
        require(args.mode == "smoke" and args.fork, "Scripted trials require a pinned smoke build")
        require(sys.platform == "linux", "Scripted trials require native Linux")
        require(
            not (args.worker_restart or operator_resume or args.initial_retry_policy),
            "Recovery profiles conflict",
        )
    if args.mode == "model" and getattr(args, "fork", None):
        require(args.fork in {"parent", "fix", "both"}, "This build is diagnostic only")
    initial_retry_policy = getattr(args, "initial_retry_policy", False)
    worker_readiness = getattr(args, "worker_readiness", False)
    surface = getattr(args, "retry_surface", None)
    if surface:
        require(
            args.fork == "both"
            and not (initial_retry_policy or operator_resume or worker_readiness)
            and (
                (args.mode == "model" and args.worker_restart)
                or (
                    args.mode == "smoke"
                    and scripted in {None, "expiry"}
                    and not args.worker_restart
                )
            ),
            "Retry surface requires combined smoke or an unassisted restart",
        )
    if worker_readiness:
        require(
            args.fork == "both"
            and (scripted == "expiry" or (args.mode == "model" and args.worker_restart))
            and not (initial_retry_policy or operator_resume),
            "Worker readiness requires the combined direct restart profile",
        )
    require(not (operator_resume and initial_retry_policy), "Recovery profiles conflict")
    worker_restart = (
        getattr(args, "worker_restart", False)
        or operator_resume
        or initial_retry_policy
        or bool(scripted)
    )
    require(
        not worker_restart or scripted or (args.mode == "model" and sys.platform == "linux"),
        "Worker restart requires real-model mode on native Linux",
    )
    upstream, model, key = model_settings(args.mode)
    root = args.output
    root.mkdir(parents=True, mode=0o700)
    for part in ("home", "state", "workspace", "temp"):
        (root / part).mkdir(mode=0o700)
    (root / "home/AppData/Local/OpenClaw/locks/openclaw-state-owners").mkdir(parents=True)
    python: Path | None = None
    provider: Provider | None = None
    processes = Processes(root)
    report: dict[str, Any] = {
        "passed": False,
        "mode": "scripted" if scripted else args.mode,
        "openclaw": OPENCLAW,
        "actual_model": args.mode == "model",
        "cleanup_errors": [],
    }
    recovery: WorkerRestart | None = None
    if surface:
        report["retry_surface"] = surface
    event_start = time.time()
    scope = ""
    docker: str | None = None

    def containers() -> list[str]:
        return (
            execute(
                [docker, "ps", "-aq", "--filter", "label=maf-sandbox.scope=" + scope],
                root,
                timeout=30,
            ).split()
            if scope and docker
            else []
        )

    try:
        docker = program("docker")
        python, claw, report["artifact"] = install(args, root, report)
        report["phase"] = "compiler-image"
        image = json.loads(execute([docker, "image", "inspect", args.image], root, timeout=30))[0][
            "Id"
        ]
        report["image"] = image
        config_file = root / "bicepconfig.json"
        config_file.write_bytes((HERE / "bicepconfig.json").read_bytes())
        config_hash = hashlib.sha256(config_file.read_bytes()).hexdigest()
        fork = "openclaw_build" in report
        provider = Provider(
            root / "tool-evidence.jsonl",
            upstream,
            model,
            key,
            args.reasoning_effort,
            fork,
            surface == "direct",
        )
        if scripted:
            provider.scripted_retry = lambda: select_scripted_retry(root, scripted)
        provider.start()
        worker_port, gateway_port = free_port(), free_port()
        require(worker_port != gateway_port, "Port allocation collided; rerun with fresh output")
        worker_token, gateway_token = secrets.token_hex(32), secrets.token_hex(32)
        token_file = root / "worker-token"
        token_file.write_text(worker_token, encoding="utf-8")
        token_file.chmod(0o600)
        worker = python.with_name("maf-bicep-mcp.exe" if os.name == "nt" else "maf-bicep-mcp")
        report["phase"] = "worker-start"
        worker_command = [
            str(worker),
            "--transport",
            "http",
            "--port",
            str(worker_port),
            "--token-file",
            str(token_file),
            "--image",
            image,
            "--config",
            str(config_file),
            "--state-dir",
            str(root / "owner"),
        ]
        processes.start("worker", worker_command, worker_environment())
        processes.ready(worker_port, "/ready", worker_token)
        owner = (root / "owner/owner").read_text().strip()
        require(re.fullmatch(r"[0-9a-f]{32}", owner), "Invalid worker owner")
        scope = "openclaw-bicep-" + owner
        endpoint_port = worker_port
        gateway_command = [program("node")]
        if scripted:
            probes = HERE.parents[2] / "scripts/experiments/openclaw_gateway_restart"
            gateway_command.extend(["--import", (probes / "observe.mjs").as_uri()])
            wire = root / "wire.log"
            wire.touch(exist_ok=False)
            if scripted != "expiry":
                endpoint_port = free_port()
                require(endpoint_port not in (gateway_port, worker_port), "Port collision")
                processes.start(
                    "notification-gate",
                    [
                        program("node"),
                        str(probes / "notification-gate.mjs"),
                        str(endpoint_port),
                        str(worker_port),
                        str(wire),
                    ],
                    {"PATH": os.environ["PATH"]},
                )
                processes.ready(endpoint_port, "/ready", worker_token)
        config = root / "state/openclaw.json"
        config.write_text(
            json.dumps(
                configuration(
                    root,
                    provider,
                    endpoint_port,
                    gateway_port,
                    worker_token,
                    gateway_token,
                    fork=fork,
                )
            ),
            encoding="utf-8",
        )
        config.chmod(0o600)
        env = gateway_environment(fork=fork)
        env.update(
            OPENCLAW_CONFIG_PATH=str(config),
            OPENCLAW_STATE_DIR=str(root / "state"),
            OPENCLAW_HOME=str(root / "home"),
            HOME=str(root / "home"),
            USERPROFILE=str(root / "home"),
            TEMP=str(root / "temp"),
            TMP=str(root / "temp"),
            TMPDIR=str(root / "temp"),
            OPENCLAW_NO_RESPAWN="1",
            OPENCLAW_SKIP_CHANNELS="1",
        )
        report["phase"] = "gateway-start"
        processes.start(
            "gateway", [*gateway_command, str(claw / "openclaw.mjs"), "gateway", "run"], env
        )
        processes.ready(gateway_port, "/health", gateway_token)
        gateway = processes.children[-1][0]
        session = "sample-" + uuid.uuid4().hex
        initial_runtime_suffix = ""
        if initial_retry_policy or scripted or worker_readiness or (surface and worker_restart):
            facts = json.loads(
                execute(
                    [
                        program("node"),
                        "-p",
                        "JSON.stringify({host:require('node:os').hostname().trim().replace(/\\.local$/i,'')||'openclaw',os:require('node:os').type()+' '+require('node:os').release()+' ('+process.arch+')',node:process.version})",
                    ],
                    root,
                )
            )
            initial_runtime_suffix = runtime_suffix(session, facts, env, fork=fork)
        if worker_restart:
            original_worker, worker_log = processes.children[0]

            def stop_worker() -> None:
                # run() admits a worker restart on native Linux only. Said again here for the
                # type checker, which knows no POSIX process groups on Windows (#3034).
                if os.name == "nt":
                    raise RuntimeError("Worker restart requires native Linux")
                require(not containers(), "Fault must precede compiler admission")
                require(gateway.poll() is None, "Gateway exited before the worker fault")
                require(original_worker.poll() is None, "Worker exited before fault injection")
                os.killpg(original_worker.pid, signal.SIGKILL)
                require(processes.wait_empty(original_worker, 10), "Worker group survived fault")
                original_worker.wait(timeout=10)
                require(original_worker.returncode == -signal.SIGKILL, "Unexpected worker exit")
                worker_log.close()
                processes.children.remove((original_worker, worker_log))
                require(not containers(), "Fault left an unexpected compiler container")

            def restart_worker() -> None:
                require(gateway.poll() is None, "Gateway exited during the worker outage")
                processes.start("worker-restarted", worker_command, worker_environment())
                processes.ready(worker_port, "/ready", worker_token)
                require(
                    (root / "owner/owner").read_text().strip() == owner,
                    "Restart changed persistent ownership",
                )
                require(not containers(), "Restart allocated an unexpected container")
                if worker_readiness:
                    require(
                        request(worker_port, "/ready", worker_token)[0] == 200
                        and all(child.poll() is None for child, _ in processes.children),
                        "Replacement worker readiness could not be confirmed",
                    )

            recovery = WorkerRestart(
                stop_worker,
                restart_worker,
                operator_resume=operator_resume,
                initial_retry_policy=initial_retry_policy,
                scripted=bool(scripted),
                worker_readiness=worker_readiness,
                retry_surface=surface,
                initial_runtime_suffix=initial_runtime_suffix,
                fork=fork,
            )
            provider.before_request = recovery.request
            provider.before_response = recovery.response
            provider.ignored_calls = recovery.ignored_calls
        source = (HERE / "main.bicep").read_text(encoding="utf-8").strip()
        require(source == INVALID, "The sample fixture must retain its deliberate type error")
        prompts = [
            INITIAL_RETRY_PROMPT if initial_retry_policy else INITIAL_PROMPT,
            "Repair the type error in the previous main.bicep, preserving the greeting hello. Keep the repair to a single output declaration, validate it with the Bicep tool, and report the compiler result.",
        ]
        if operator_resume:
            prompts[0] += (
                " If the tool call fails, report the failure and wait for my next message."
                " Do not retry on this turn."
            )
            prompts.insert(1, RESUME_PROMPT)
        report["turns"] = []
        for index, prompt in enumerate(prompts):
            repaired = index == len(prompts) - 1
            report["phase"] = "repair-turn" if repaired else "invalid-turn"
            turn = uuid.uuid4().hex
            if operator_resume:
                assert recovery is not None
                require(gateway.poll() is None, "Gateway exited between user turns")
                if index == 1:
                    report["phase"] = "operator-resume-turn"
                    recovery.resume(turn, session)
            status, data = request(
                gateway_port,
                "/v1/chat/completions",
                gateway_token,
                {
                    "model": "openclaw",
                    "user": session,
                    "messages": [{"role": "user", "content": prompt + " sample-turn=" + turn}],
                },
            )
            require(status == 200, "Gateway turn failed; inspect private logs")
            answer = json.loads(data)["choices"][0]["message"]["content"]
            (root / f"answer-{index + 1}.json").write_text(json.dumps(answer), encoding="utf-8")
            require(not provider.errors, "Provider failed during the turn")
            if operator_resume:
                assert recovery is not None
                require(gateway.poll() is None, "Gateway exited during a user turn")
                if index == 0:
                    require(not provider.records, "Interrupted turn produced a compiler result")
                    require(not containers(), "Interrupted turn left owned containers")
                    recovery.complete_turn(turn, session, 0)
                    continue
            measured = check_turn(
                provider.records,
                turn,
                repaired=repaired,
                image=image,
                config_hash=config_hash,
                fork=fork,
            )
            if operator_resume:
                assert recovery is not None
                recovery.complete_turn(turn, session, measured["calls"])
                measured.update(turn_sha256=fingerprint(turn), session_sha256=fingerprint(session))
            require(not containers(), "Owned containers remain after a completed turn")
            report["turns"].append(measured)
            print("[measured] " + json.dumps({"turn": index + 1, **measured}), flush=True)
        if recovery is not None:
            report["recovery"] = recovery.result()
            require(
                [turn["calls"] for turn in report["turns"]] == [1, 1],
                "Recovery requires exactly one successful execution per turn",
            )
            events = capture_container_events(docker, root, scope, event_start)
            report["recovery"]["containers"] = check_container_events(
                events, scope, recovery.events[2]["time_ns"]
            )
        report["passed"] = True
        report["phase"] = "complete"
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        report["error_code"] = {
            "No observed Bicep tool result for this turn": "missing-tool-result",
            "Expected one inline source": "source-count",
            "Unexpected source path": "source-path",
            "Missing submitted source": "source-missing",
            "Result belongs to another tool": "tool-identity",
            "Tool returned an error": "tool-error",
            "Expected one projected result item": "result-count",
            "Cleanup was not confirmed": "compiler-cleanup",
            "Wrong compiler image": "compiler-image",
            "Wrong compiler configuration": "compiler-config",
            "Result/source mismatch": "compiler-source",
            "Compiler did not complete": "compiler-incomplete",
            "Compiler result is not authoritative": "compiler-status",
            "Expected an invalid first verdict": "compiler-verdict",
            "First turn changed the supplied source": "changed-invalid-source",
            "Provider failed during the turn": "provider-failed",
            "Gateway turn failed; inspect private logs": "gateway-failed",
            "Last repair did not validate": "repair-invalid",
            "Expected the minimal greeting-preserving repair": "repair-shape",
        }.get(str(exc), "other")
        if isinstance(exc, subprocess.CalledProcessError):
            report["setup_exit_code"] = exc.returncode
        setup = root / "setup.log"
        if setup.exists():
            log = setup.read_text(encoding="utf-8", errors="replace")
            report["setup_error_codes"] = [
                code
                for code in (
                    "ETARGET",
                    "E404",
                    "E401",
                    "EACCES",
                    "ENOENT",
                    "ERESOLVE",
                    "No solution found",
                    "AssertionError",
                    "ModuleNotFoundError",
                )
                if code in log
            ]
        report["error"] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
    finally:
        # Provider callbacks must finish before the process ownership set is torn down.
        if provider is not None:
            try:
                provider.close()
            except Exception as exc:
                report["cleanup_errors"].append("Provider cleanup: " + type(exc).__name__)
            if args.mode == "model" or scripted:
                report["provider"] = provider.observations()
        if recovery is not None:
            report.setdefault(
                "recovery",
                {
                    "profile": recovery.profile,
                    "attempts": len(recovery.attempts),
                    **({"resume_check": recovery.resume_check} if operator_resume else {}),
                    **(
                        {
                            "policy_check": recovery.policy_check,
                            "policy_diagnostic": recovery.policy_diagnostic,
                        }
                        if recovery.check_prompt
                        else {}
                    ),
                    "events": recovery.events,
                },
            )
            if surface:
                report["recovery"]["decisions"] = recovery.decisions
        report["cleanup_errors"].extend(processes.close())
        try:
            if not scope and (root / "owner/owner").exists():
                owner = (root / "owner/owner").read_text().strip()
                require(re.fullmatch(r"[0-9a-f]{32}", owner), "Invalid retained owner")
                scope = "openclaw-bicep-" + owner
            remaining = containers()
            if remaining:
                assert docker is not None
                report["cleanup_errors"].append(
                    "Worker stopped with owned containers; emergency purge required"
                )
                execute([docker, "rm", "-f", *remaining], root, timeout=60)
            report["owned_empty"] = not containers()
            if scope and python is not None:
                execute(
                    [
                        str(python),
                        "-I",
                        "-B",
                        "-c",
                        "from pathlib import Path; from maf_sandbox_mcp.server import ownership; import sys; c=ownership(Path(sys.argv[1])); c.__enter__(); c.__exit__(None,None,None)",
                        str(root / "owner"),
                    ],
                    root,
                    timeout=30,
                )
                report["owner_lock_released"] = True
        except Exception as exc:
            report["cleanup_errors"].append(type(exc).__name__)
        if recovery is not None and docker and scope:
            try:
                capture_container_events(docker, root, scope, event_start)
            except Exception as exc:
                report["event_capture_error_type"] = type(exc).__name__
                report["passed"] = False
        report["processes_stopped"] = processes.stopped
        report["stop_method"] = (
            "Windows job termination with zero active processes"
            if os.name == "nt"
            else "POSIX process-group termination with confirmed absence"
        )
        report["passed"] = bool(
            report["passed"]
            and not report["cleanup_errors"]
            and report.get("owned_empty")
            and report.get("owner_lock_released")
            and report["processes_stopped"]
        )
        (root / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    """Validate operator inputs before creating the isolated sample environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("smoke", "model"), default="smoke")
    parser.add_argument(
        "--reasoning-effort",
        choices=("provider-default", "none"),
        default="provider-default",
        help="Explicit Chat Completions compatibility setting for the selected model",
    )
    parser.add_argument(
        "--worker-restart",
        action="store_true",
        help="Qualify a real-model retry after a controlled pre-admission worker outage on Linux",
    )
    parser.add_argument(
        "--initial-retry-policy",
        action="store_true",
        help="Add an initial one-retry instruction to the controlled worker-restart profile",
    )
    parser.add_argument(
        "--operator-resume",
        action="store_true",
        help="Send one explicit resume turn after a controlled worker restart on Linux",
    )
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument(
        "--image",
        required=True,
        help="Already pulled immutable Docker image ID or repository digest",
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="New private directory outside the checkout"
    )
    parser.add_argument(
        "--openclaw",
        type=Path,
        help="Reuse the pinned package or supply the prepared directory for --fork",
    )
    parser.add_argument("--fork", choices=REVISIONS, help="Verify and run this pinned source build")
    parser.add_argument("--scripted-retry", choices=("immediate", "earlyrepeat", "expiry"))
    parser.add_argument("--worker-readiness", action="store_true")
    parser.add_argument("--retry-surface", choices=("directory", "direct"))
    args = parser.parse_args()
    if args.fork and not args.openclaw:
        parser.error("--fork requires --openclaw")
    args.wheel, args.output = args.wheel.resolve(), args.output.resolve()
    if args.openclaw:
        args.openclaw = args.openclaw.resolve()
    require(args.wheel.is_file(), "Build the worker wheel first")
    require(not args.output.exists(), "Use a new output directory")
    require(
        not args.output.is_relative_to(HERE.parents[2]), "Keep private output outside the checkout"
    )
    require(
        re.fullmatch(r"(?:sha256:|[^\s]+@sha256:)[0-9a-f]{64}", args.image),
        "Supply an immutable image identity",
    )
    report = run(args)
    print(
        "[measured] "
        + json.dumps(
            {
                k: report[k]
                for k in ("passed", "mode", "actual_model", "processes_stopped", "cleanup_errors")
            }
        )
    )
    if not report["passed"]:
        raise SystemExit("Sample failed; inspect report.json and private logs in --output")


if __name__ == "__main__":
    main()
