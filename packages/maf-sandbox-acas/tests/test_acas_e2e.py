"""Live tests against a real ACA sandbox group and a real sandbox image.

Skipped without ``ACAS_SANDBOX_ENDPOINT``, so it is inert for anyone without a sandbox group.
``MAF_SANDBOX_ACAS_E2E_IMAGE`` gates only the probes that need an image this deployment
*imported*: the prebuilt-image probes name something the service already provides, and a group
that has imported nothing is exactly the deployment they exist for. Unlike ``test_docker_e2e.py``
this cannot run on
every pull request: every sandbox here is a billable Azure resource, so it is wired to the
``acas-e2e`` job in ``verify-live.yml`` and runs on demand and after a release that could change
what it exercises.

**Why it exists.** Until this suite, the only thing that ever touched the real ACAS data plane
was ``samples/01_acas_bicep`` and ``samples/03_acas_codeact`` — a sample, driven by a model,
gating a backend (#306). A sample proves a happy path; it cannot cover a refusal. Nothing
exercised the symlinked-parent walk, the cap refusal, the stat-then-read contract, or teardown
against the service rather than against this process's memory. This is also the backend where a
mocked test is least likely to match reality: #139 and #142 both turned on the difference
between what the SDK reports and what the payload actually carries, so the suite checks typed metadata against real links and directories (#136).

**It is the first exercise of four probes against the service.** ``maf_sandbox.conformance``
holds the pull surface to one shared set, four of which require
:data:`~maf_sandbox.Capability.FILES_LIST`. `maf-sandbox-acas` is the only backend that declares
it, so those four skip in ``test_docker_e2e.py`` — the only live suite a pull request can run —
and everywhere else a real backend has ever answered them. They are *not* unrun:
``test_acas_backend.py``'s ``TestTheSharedConformanceSuite`` puts all of them to a fake on every
pull request, and says in its own docstring that it is the closest available until a live run
exists. This is that run, and the difference is the whole point of the suite: a fake answers
what this package believes, and #139 and #142 were both the package believing wrong.

:class:`TestFilesOutAgainstTheRealService` asserts that none of them skipped here, because a
suite that quietly skips a third of itself is the shape of a green run that attacked nothing.

**Cost discipline.** The acquire-directory probe adds one sandbox per configured image to the
four sandboxes used by the other probes, and two more only where
``MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE`` names one whose guest is not root — the non-root class
shares one, the cold-refusal probe creates a second that the backend under test deletes, and the
write-road class needs a third, on a base its guest can write into. The probes and refusals share one,
acquired by a module-scoped fixture and disposed at the end; the lifecycle test needs its own
because it disposes as the thing under test; the prebuilt-image test needs its own because a
bare catalogue name is only evidence if it boots one; the egress leg needs its own because only
an ``ALLOWLIST`` sandbox has a host it may reach and a host it may not. Three more isolate the
command compatibility checks, including two guests whose executables are deliberately removed.
Two policy-reuse sandboxes verify disposal between different policies.
The controlled read-window measurements add one sandbox per configured root/non-root image.
Everything runs on one
event loop, deliberately: the backend caches its group client per loop, so a second loop would
build a second transport against the same sandbox.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import shlex
import sys
import uuid
from collections.abc import Coroutine
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from maf_sandbox import (
    Capability,
    Egress,
    EntryKind,
    OsFamily,
    SandboxCapabilityNotSupported,
    SandboxKey,
    SandboxRouter,
    SandboxSpec,
    SandboxTransferCapExceeded,
    guest_run_layout,
    launcher_script,
)
from maf_sandbox.conformance import (
    FILES_DELETE_PROBES,
    FILES_OUT_PROBES,
    ConformancePaths,
    PosixGuestSubject,
    assert_call_scope_conformance,
    assert_egress_conformance,
    assert_exec_conformance,
    assert_files_delete_conformance,
    assert_files_in_conformance,
    assert_files_out_conformance,
)

from maf_sandbox_acas._credentials import default_binding

# Feature-detected, not floored: the published-cores gate runs this suite against every
# core the range admits, and cores before 0.23 have no Sandbox.reclaim to conform to.
try:
    from maf_sandbox.conformance import assert_reclaim_conformance
except ImportError:
    assert_reclaim_conformance = None

from maf_sandbox_acas import AcasEgressPolicyConflict, AcasSandboxBackend, AcasSandboxConfig

_ROOT = Path(__file__).resolve().parents[1]
_RECOVERY_SPEC = importlib.util.spec_from_file_location(
    "recover_lifecycle_policy", _ROOT / "scripts" / "recover_lifecycle_policy.py"
)
assert _RECOVERY_SPEC and _RECOVERY_SPEC.loader
recovery = importlib.util.module_from_spec(_RECOVERY_SPEC)
sys.modules[_RECOVERY_SPEC.name] = recovery
_RECOVERY_SPEC.loader.exec_module(recovery)

_ENDPOINT = os.environ.get("ACAS_SANDBOX_ENDPOINT")
#: A bare `repository:tag` in the configured registry, as the samples pass. Read from the
#: environment rather than written down here so a local tag never becomes a committed one; any
#: Linux image with `sh`, `ln`, `cat`, `mkfifo` and — for the egress leg — `curl` will do.
_IMAGE = os.environ.get("MAF_SANDBOX_ACAS_E2E_IMAGE")

_QUALIFY = os.environ.get("MAF_SANDBOX_ACAS_E2E_QUALIFY") == "1"
if _QUALIFY and not (_ENDPOINT and _IMAGE and os.environ.get("MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE")):
    raise pytest.UsageError(
        "ACAS qualification requires the endpoint and both root and non-root images"
    )

pytestmark = pytest.mark.skipif(
    not _ENDPOINT,
    reason="needs ACAS_SANDBOX_ENDPOINT and an Azure identity the sandbox group accepts",
)

_WORK = "/maf-sandbox/work"
#: Keep the one deliberately blocked FIFO read brief without shortening ordinary transfers.
_FIFO_READ_TIMEOUT = 20.0
_EXEC_TIMEOUT = 60.0

#: The egress probe's hosts (#402). Allowed is the AVM registry the bicep kind reaches;
#: denied is any host off the allowlist. The image the group imports must carry `curl`.
_EGRESS_ALLOWED_HOST = "mcr.microsoft.com"
_EGRESS_DENIED_URL = "https://pypi.org/simple/"


def _config(**overrides: Any) -> AcasSandboxConfig:
    return AcasSandboxConfig(
        endpoint=_ENDPOINT or "",
        subscription_id=os.environ.get("ACAS_SANDBOX_SUBSCRIPTION_ID", ""),
        resource_group=os.environ.get("ACAS_SANDBOX_RESOURCE_GROUP", ""),
        sandbox_group=os.environ.get("ACAS_SANDBOX_GROUP", ""),
        registry=os.environ.get("ACAS_SANDBOX_REGISTRY", ""),
        **overrides,
    )


def _spec(**overrides: Any) -> SandboxSpec:
    """The shared spec, and the one place the imported image is required.

    The skip lives here rather than in the module's marker so that a sandbox group which has
    imported nothing still runs the prebuilt-image probes — the deployment those exist for is
    precisely the one with no import to name.
    """
    if not _IMAGE:
        pytest.skip(
            "needs MAF_SANDBOX_ACAS_E2E_IMAGE — a repository:tag imported into the sandbox group"
        )
    return SandboxSpec(kind="e2e", image=_IMAGE, work_dir=_WORK, **overrides)


def _logged_sandbox_id(message: str) -> str:
    """The id out of a lifecycle line, which spells it `id=<sandbox>` before its other fields."""
    return message.split("id=", 1)[1].split(" ", 1)[0]


def _key(scope: str) -> SandboxKey:
    return SandboxKey(scope=scope, thread_id="thread-1", agent_id="devops-engineer")


class _Live:
    """One acquired sandbox, its backend, the spec that acquired it, and their loop.

    `run` returns through `acquire` before it awaits anything, and must: the service suspends a
    sandbox left idle for ``auto_suspend_seconds``, the data plane does not start a suspended
    one, and the gaps between this module's classes are longer than that interval. On a warm
    key requiring nothing the return costs one control-plane read (#1097).
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        backend: AcasSandboxBackend,
        key: SandboxKey,
        spec: SandboxSpec,
        sandbox: Any,
    ) -> None:
        self._loop = loop
        self.backend = backend
        self.key = key
        self.spec = spec
        self.sandbox = sandbox

    def run(self, coroutine: Coroutine[Any, Any, Any]) -> Any:
        """Put this sandbox back in the running state, then await ``coroutine`` on the loop."""
        return self._loop.run_until_complete(self._after_resuming(coroutine))

    async def _after_resuming(self, coroutine: Coroutine[Any, Any, Any]) -> Any:
        try:
            reacquired = await self.backend.acquire(self.key, self.spec)
            # `acquire` creates a replacement where a resume failed, and every coroutine the
            # caller already built still addresses the sandbox that went away.
            assert reacquired.instance_id == self.sandbox.instance_id, (
                f"the {self.spec.kind!r} sandbox was replaced rather than resumed: "
                f"{self.sandbox.instance_id} -> {reacquired.instance_id}"
            )
        except BaseException:
            # The caller built the coroutine before handing it over, so failing here would
            # leave it un-awaited as well — a warning naming the caller's line, not this one.
            coroutine.close()
            raise
        return await coroutine


@pytest.fixture(scope="module")
def loop():
    """One loop for the module.

    `AcasSandboxBackend` caches its group client per event loop — an azure-core async client
    binds its transport to the loop that created it — so `asyncio.run` per test, which the
    docker suite can afford, would build a fresh transport for every assertion against a
    sandbox created on a loop that is already closed.
    """
    loop = asyncio.new_event_loop()
    try:
        yield loop
    finally:
        loop.close()


@pytest.fixture(scope="module")
def live(loop):
    """The shared sandbox. One billable resource for every probe and refusal below."""
    backend = AcasSandboxBackend(_config())
    scope = f"e2e-{uuid.uuid4()}"
    key = _key(scope)
    # Above the guard, unlike the acquire: `_spec` skips a group that has imported nothing, and
    # a skip there would otherwise pay for a teardown that has nothing to tear down.
    spec = _spec()
    try:
        # Inside the guard, not above it. `_get_or_create` registers the id only after the
        # long-running create returns, so an acquire that creates the sandbox and *then* fails
        # — a transport drop, a poller timeout — leaves a running billable microVM this process
        # never learned the id of. dispose_scope finds it anyway, by label, which is the whole
        # reason it is the teardown here; it cannot do that from outside the try.
        sandbox = loop.run_until_complete(backend.acquire(key, spec))
        yield _Live(loop, backend, key, spec, sandbox)
    finally:
        loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
        loop.run_until_complete(backend.aclose())


async def _drains_to_empty(
    backend: AcasSandboxBackend, scope: str, *, attempts: int = 10, delay: float = 6.0
) -> int:
    """Purge ``scope`` until the service reports nothing left; return the rounds it took.

    The claim is convergence, not a single reading: deletion is asynchronous here, so the first
    round can legitimately find a sandbox that is already terminating and delete it again.
    What must not happen is that it never empties.
    """
    for round_number in range(1, attempts + 1):
        if (await backend.dispose_scope(scope, "thread-1")).disposed == 0:
            return round_number
        await asyncio.sleep(delay)
    raise AssertionError(
        f"{scope} still had sandboxes after {attempts} purges over "
        f"{attempts * delay:.0f}s; teardown is not reaching the service"
    )


def _subject(live: _Live) -> PosixGuestSubject:
    return PosixGuestSubject(
        sandbox=live.sandbox,
        working_directory=_WORK,
        # The backend's own frozenset, not a narrower one: passing less is how a run skips the
        # probes that matter and reports success anyway.
        capabilities=live.backend.declarations.capabilities,
        exec_timeout=_EXEC_TIMEOUT,
        exec_cleanup_timeout=30.0,
    )


class TestALiveSandbox:
    """Acquire, run, reuse, and leave nothing behind — read back from the service."""

    def test_write_exec_reuse_and_dispose_round_trip(self, loop):
        from maf_sandbox.conformance import assert_fresh_acquire_conformance

        scope = f"e2e-{uuid.uuid4()}"
        backend = AcasSandboxBackend(_config())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            await assert_fresh_acquire_conformance(
                sandbox, lambda: backend.acquire(_key(scope), _spec())
            )

            await sandbox.write_file(
                f"{_WORK}/nested/deep/main.txt", "param naïve string\n", working_directory=_WORK
            )
            read_back = await sandbox.exec(
                ["cat", "nested/deep/main.txt"], working_directory=_WORK, timeout=_EXEC_TIMEOUT
            )
            assert read_back.exit_code == 0, read_back.stderr
            assert read_back.stdout == "param naïve string\n"

            failing = await sandbox.exec("exit 7", working_directory=_WORK, timeout=_EXEC_TIMEOUT)
            assert failing.exit_code == 7

            # `acquire` is get-or-create, and this backend is the warm-reuse one: a second
            # acquire on the same key must resume the same sandbox rather than bill a new one.
            warm = await backend.acquire(_key(scope), _spec())
            assert warm.sandbox_id == sandbox.sandbox_id

            await backend.dispose(_key(scope))

            # Read back through a *fresh* backend, which has an empty registry, so this asks
            # the service by label rather than this process's memory. A suspended-but-undeleted
            # sandbox is still found there, which is the thing worth proving does not happen.
            fresh = AcasSandboxBackend(_config())
            try:
                rounds = await _drains_to_empty(fresh, scope)
            finally:
                await fresh.aclose()
            assert rounds >= 1

        try:
            loop.run_until_complete(scenario())
        finally:
            loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
            loop.run_until_complete(backend.aclose())


class TestImageCommandProbes:
    """Exercise real guest commands; every mutation stays in a disposable sandbox."""

    def test_requested_commands_work_and_the_same_sandbox_is_reused(self, loop):
        backend = AcasSandboxBackend(_config())
        key = _key(f"e2e-command-{uuid.uuid4()}")
        spec = _spec(requires=frozenset({Capability.EXEC, Capability.HOST_TOOLS}))

        async def scenario():
            try:
                sandbox = await backend.acquire(key, spec)
                ran = await sandbox.exec("printf ready", working_directory="/", timeout=30)
                assert ran.exit_code == 0 and ran.stdout == "ready", ran.stderr
                assert (await backend.acquire(key, spec)).instance_id == sandbox.instance_id
            finally:
                await _drains_to_empty(backend, key.scope)
                await backend.aclose()

        loop.run_until_complete(scenario())

    @pytest.mark.parametrize(
        "command,capability", [("sh", Capability.EXEC), ("nohup", Capability.HOST_TOOLS)]
    )
    def test_missing_commands_refuse_a_stronger_warm_request(
        self, loop, command, capability, caplog
    ):
        backend = AcasSandboxBackend(_config())
        key = _key(f"e2e-command-{uuid.uuid4()}")
        # Establish the independent removal observation before taking away any shell.
        spec = _spec(requires=frozenset({Capability.FILES_DELETE}))
        required = _spec(requires=frozenset({capability}))

        async def scenario():
            try:
                sandbox = await backend.acquire(key, spec)
                changed = await sandbox.exec(
                    f"cp /bin/{command} /tmp/maf-command-backup && "
                    f"rm -f /bin/{command} /usr/bin/{command}",
                    working_directory="/",
                    timeout=30,
                )
                assert changed.exit_code == 0, changed.stderr
                assert changed.stdout_bytes == changed.stderr_bytes == b""
                if command == "sh":
                    assert "ACAS exec capture scratch cleanup failed" in caplog.text
                for _ in range(2):
                    with pytest.raises(SandboxCapabilityNotSupported, match=str(capability)):
                        await backend.acquire(key, required)
                assert (await backend.acquire(key, spec)).instance_id == sandbox.instance_id
                if command == "nohup":
                    restored = await sandbox.exec(
                        ["cp", "/tmp/maf-command-backup", "/bin/nohup"],
                        working_directory="/",
                        timeout=30,
                    )
                    assert restored.exit_code == 0, restored.stderr
                    assert (await backend.acquire(key, required)).instance_id == sandbox.instance_id
            finally:
                await _drains_to_empty(backend, key.scope)
                await backend.aclose()

        loop.run_until_complete(scenario())


class TestTheDeclaredGuestFamilyAgainstTheRealService:
    """Verify the guest family and retain the router's adopted sandbox for the shared probes."""

    def test_a_workload_requiring_posix_is_served_and_runs(self, live):
        spec = _spec(requires_os_family=OsFamily.POSIX)
        router = SandboxRouter([live.backend])
        router.ensure_can_serve(spec)
        sandbox = live.run(router.acquire(live.key, spec))
        live.sandbox = sandbox
        # At `/` rather than `_WORK`: what this asserts is the guest's grammar and argv, which
        # every Linux image answers for, not a directory some of them carry.
        ran = live.run(
            sandbox.exec(["sh", "-c", "printf posix"], working_directory="/", timeout=_EXEC_TIMEOUT)
        )
        assert ran.exit_code == 0, ran.stderr
        assert ran.stdout == "posix"


@pytest.fixture(scope="module")
def probe_results(live):
    """One conformance run, shared. Planting the hostile layout twice buys nothing."""
    return live.run(assert_files_out_conformance(_subject(live)))


@pytest.fixture(scope="module")
def files_in_results(live):
    """One FILES_IN run, shared with the write-fidelity assertions below."""

    async def scenario():
        # The outside-write control execs there even when FILES_OUT did not plant its layout.
        outside = ConformancePaths.under(_WORK).outside
        prepared = await live.sandbox.exec(
            ["mkdir", "-p", outside], working_directory="/", timeout=_EXEC_TIMEOUT
        )
        assert prepared.exit_code == 0, prepared.stderr
        return await assert_files_in_conformance(_subject(live))

    return live.run(scenario())


@pytest.fixture(scope="module")
def files_delete_results(live):
    """The FILES_DELETE probes, against the capability this backend declares."""
    return live.run(assert_files_delete_conformance(_subject(live)))


@pytest.fixture(scope="module")
def service_link_delete(live):
    """Measure service-side deletion independently of backend capabilities."""
    paths = ConformancePaths.under(_WORK)

    async def sh(*argv: str) -> int:
        result = await live.sandbox.exec(list(argv), working_directory="/", timeout=_EXEC_TIMEOUT)
        return result.exit_code

    async def survives(path: str) -> bool:
        return await sh("test", "-e", path) == 0

    async def plant_link(link: str, target: str) -> None:
        made = await live.sandbox.exec(
            ["ln", "-s", target, link], working_directory="/", timeout=_EXEC_TIMEOUT
        )
        assert made.exit_code == 0, f"could not plant {link}: {made.stderr}"
        # Proven, never assumed: a delete measured over a *copy* of the target would report
        # "the target survived" for the wrong reason and read as the safe answer.
        read_back = await live.sandbox.exec(
            ["readlink", link], working_directory="/", timeout=_EXEC_TIMEOUT
        )
        assert read_back.exit_code == 0 and read_back.stdout.strip() == target, (
            f"{link} is not a symlink to {target}: {read_back.stdout!r}"
        )

    async def scenario() -> dict[str, bool]:
        async with live.sandbox.client_lease():
            sc = live.sandbox._sc
            measured: dict[str, bool] = {}
            # Its own layout: this fixture must not depend on another module fixture having run,
            # and `ln` needs the directory before `write_file` has had cause to create it.
            assert await sh("mkdir", "-p", paths.work, paths.outside) == 0

            # Both flag values: `recursive` may select a different server-side operation entirely,
            # so a service that unlinks safely on one and resolves on the other would pass a
            # measurement that only asked once.
            for name, recursive in (("svc-link-file", False), ("svc-link-file-rec", True)):
                target = f"{paths.outside}/{name}-target.txt"
                await sc.write_file(target, b"outside the working directory\n")
                await plant_link(f"{paths.work}/{name}", target)
                await sc.delete_file(f"{paths.work}/{name}", recursive=recursive)
                measured[f"{name}-link-gone"] = not await survives(f"{paths.work}/{name}")
                measured[f"{name}-target-survives"] = await survives(target)

            # A link to a directory, where a resolving recursive delete would empty the target.
            await sc.write_file(
                f"{paths.outside}/svc-linked-dir/inside.txt", b"in the linked dir\n"
            )
            await plant_link(f"{paths.work}/svc-link-dir", f"{paths.outside}/svc-linked-dir")
            await sc.delete_file(f"{paths.work}/svc-link-dir", recursive=True)
            measured["dir-link-gone"] = not await survives(f"{paths.work}/svc-link-dir")
            measured["dir-survives"] = await survives(f"{paths.outside}/svc-linked-dir")
            measured["dir-contents-survive"] = await survives(
                f"{paths.outside}/svc-linked-dir/inside.txt"
            )

            # The link as a *parent* component. POSIX resolves every component but the last, so a
            # service that did not would be the surprise here.
            await sc.write_file(
                f"{paths.outside}/svc-parent/child.txt", b"through a linked parent\n"
            )
            await plant_link(f"{paths.work}/svc-link-parent", f"{paths.outside}/svc-parent")
            await sc.delete_file(f"{paths.work}/svc-link-parent/child.txt", recursive=False)
            measured["linked-parent-resolved"] = not await survives(
                f"{paths.outside}/svc-parent/child.txt"
            )

            # Interior links must be measured separately from the path named in the request.
            await sc.write_file(f"{paths.outside}/svc-interior.txt", b"pointed at from inside\n")
            await sc.write_file(f"{paths.work}/svc-tree/leaf.txt", b"in the tree\n")
            await plant_link(
                f"{paths.work}/svc-tree/inside-link", f"{paths.outside}/svc-interior.txt"
            )
            await sc.delete_file(f"{paths.work}/svc-tree", recursive=True)
            measured["tree-gone"] = not await survives(f"{paths.work}/svc-tree")
            measured["interior-target-survives"] = await survives(
                f"{paths.outside}/svc-interior.txt"
            )
            return measured

    return live.run(scenario())


class TestWhatTheServiceDoesWithALinkOnDelete:
    """Regression coverage for the service-side deletion measurements."""

    def test_a_link_named_directly_is_unlinked_and_its_target_kept(self, service_link_delete):
        """Both flag values — `recursive` may reach a different operation on the service."""
        for name in ("svc-link-file", "svc-link-file-rec"):
            assert service_link_delete[f"{name}-link-gone"], f"{name}: the link is still there"
            assert service_link_delete[f"{name}-target-survives"], (
                f"{name}: the service resolved the link and deleted the target — a guest "
                "choosing that target would delete outside the working directory"
            )

    def test_a_link_to_a_directory_is_unlinked_rather_than_emptied(self, service_link_delete):
        """The `rm -rf <link>/` shape: resolving here empties a tree the guest chose."""
        assert service_link_delete["dir-link-gone"], "the link to the directory is still there"
        assert service_link_delete["dir-survives"], "the linked directory itself was removed"
        assert service_link_delete["dir-contents-survive"], (
            "the service emptied the directory the link pointed at"
        )

    def test_a_linked_parent_is_resolved_which_is_why_the_backend_refuses_one(
        self, service_link_delete
    ):
        """Not a defect — POSIX resolves every component but the last, and so does this.

        It is the reason `_refuse_symlinked_ancestors` runs before the delete: the filesystem
        path check is the backend's to refuse, because the service will follow it.
        """
        assert service_link_delete["linked-parent-resolved"], (
            "the service did NOT resolve a linked parent — surprising rather than unsafe, but "
            "the backend's parent refusal is written against the opposite, so say so"
        )

    def test_a_link_inside_a_recursive_delete_is_unlinked_not_followed(self, service_link_delete):
        """A recursive service delete must unlink interior links without following them."""
        assert service_link_delete["tree-gone"], "the recursively deleted tree is still there"
        assert service_link_delete["interior-target-survives"], (
            "a recursive delete resolved an interior link and removed a file outside the "
            "tree during a recursive service delete"
        )


class TestFilesOutAgainstTheRealService:
    """The shared probes, against the service rather than a fake that agrees with this package."""

    def test_the_shared_probes_come_back_clean(self, probe_results):
        # assert_files_out_conformance raises ConformanceFailure naming every probe that failed,
        # so reaching here is the pass. This asserts the run happened at all.
        assert probe_results, "the conformance run returned no results"

    def test_no_probe_skipped_against_the_backend_that_declares_them(self, probe_results):
        """The coverage claim, measured rather than assumed.

        A skip is legitimate wherever `FILES_LIST` is not declared, so `run_files_out_probes`
        cannot refuse one the way it refuses a missing `FILES_OUT`. Against *this* backend it
        is not legitimate, so the assertion lives here — and it is what a green summary hides:
        four of these probes are the listing ones, and a run that skipped them would report
        exactly the same success as one that ran them.
        """
        results = probe_results
        skipped = {result.probe.name: result.skipped for result in results if result.skipped}
        assert not skipped, f"probes skipped against a backend that declares them: {skipped}"

        needs_listing = {
            probe.name for probe in FILES_OUT_PROBES if Capability.FILES_LIST in probe.requires
        }
        assert needs_listing, "no probe requires FILES_LIST; this test is measuring nothing"
        passed = {result.probe.name for result in results if result.passed}
        assert needs_listing <= passed, f"not run: {sorted(needs_listing - passed)}"

    def test_a_written_output_stats_and_reads_back_byte_identical(self, live):
        content = "diagnostics: naïve ✓\n".encode()

        async def scenario() -> None:
            await live.sandbox.write_file(
                f"{_WORK}/out/report.txt", content, working_directory=_WORK
            )

            entry = await live.sandbox.stat_file("out/report.txt", working_directory=_WORK)
            assert entry is not None
            assert entry.kind is EntryKind.FILE
            assert entry.size_bytes == len(content)

            read = await live.sandbox.read_file(
                "out/report.txt", working_directory=_WORK, max_bytes=1 << 20
            )
            assert read == content

        live.run(scenario())

    def test_an_over_cap_output_is_refused_on_the_stat_before_its_content_moves(self, live):
        async def scenario() -> None:
            await live.sandbox.write_file(
                f"{_WORK}/out/big.txt", b"x" * 4096, working_directory=_WORK
            )
            with pytest.raises(SandboxTransferCapExceeded):
                await live.sandbox.read_file("out/big.txt", working_directory=_WORK, max_bytes=1024)

        live.run(scenario())

    def test_a_directory_is_refused_rather_than_read(self, live):
        async def scenario() -> None:
            await live.sandbox.write_file(
                f"{_WORK}/adir/child.txt", b"child\n", working_directory=_WORK
            )
            entry = await live.sandbox.stat_file("adir", working_directory=_WORK)
            assert entry is not None
            assert entry.kind is EntryKind.DIRECTORY
            with pytest.raises(OSError) as refused:
                await live.sandbox.read_file("adir", working_directory=_WORK, max_bytes=1 << 20)
            # FileNotFoundError is an OSError, and `read_file` raises it when its own re-stat
            # comes back None — so a bare `raises(OSError)` passes on a directory that was
            # never there and the refusal under test never happens.
            assert not isinstance(refused.value, FileNotFoundError), (
                "the directory was missing, so this passed without refusing anything"
            )

        live.run(scenario())

    def test_a_missing_file_stats_as_none_and_reads_as_not_found(self, live):
        async def scenario() -> None:
            assert await live.sandbox.stat_file("out/absent.txt", working_directory=_WORK) is None
            with pytest.raises(FileNotFoundError):
                await live.sandbox.read_file(
                    "out/absent.txt", working_directory=_WORK, max_bytes=1 << 20
                )

        live.run(scenario())


class TestFilesInAgainstTheRealService:
    """The write surface's fidelity probes — bytes, UTF-8, replacement, implicit parents."""

    def test_the_files_in_probes_come_back_clean(self, files_in_results):
        results = files_in_results
        assert results, "the FILES_IN conformance run returned no results"
        skipped = {result.probe.name: result.skipped for result in results if result.skipped}
        assert not skipped, f"probes skipped against a backend that declares FILES_IN: {skipped}"


class TestFilesDeleteAgainstTheRealService:
    """The declared FILES_DELETE capability is exercised by the shared probes."""

    def test_acquire_observes_guest_removal_compatibility(self, live: _Live):
        sandbox = live.run(
            live.backend.acquire(live.key, _spec(requires=frozenset({Capability.FILES_DELETE})))
        )

        assert sandbox.sandbox_id == live.sandbox.sandbox_id
        held = next(iter(live.backend._registry.values()))
        assert held.probed and held.removal is True

    def test_every_delete_probe_reached_a_verdict(self, files_delete_results):
        results = files_delete_results
        assert results, "the FILES_DELETE conformance run returned no results"
        assert all(result.skipped is None for result in results)
        assert all(result.failure is None for result in results)
        assert len(results) == len(FILES_DELETE_PROBES)


class TestWhatOnlyTheServiceCanSay:
    """Contracts written against the payload, where a mock agreeing with us proves nothing."""

    def test_a_fifo_is_refused_by_the_read_timeout_rather_than_hanging(self, live, monkeypatch):
        """The case `read_file`'s own comment names, and the only place it can be checked.

        The service reports a FIFO exactly as an empty regular file — same mode, both type
        flags false — so the classification before the read cannot refuse one, and the read
        never returns. `read_timeout_seconds` is what turns hanging the caller's turn into a
        refusal, and a mock cannot demonstrate that because a mock decides what a stat says.
        """

        async def scenario() -> None:
            # This test plants its own directory. It used to rely on `out/` existing because a
            # test in another class had written into it first, so running this one alone made
            # `mkfifo` fail with "No such file or directory" — and the guard below then reported
            # a missing mkfifo and skipped green, dropping the only coverage of the read
            # timeout. A skip that misnames its own cause is worse than a failure.
            await live.sandbox.write_file(f"{_WORK}/out/.keep", b"", working_directory=_WORK)

            planted = await live.sandbox.exec(
                ["mkfifo", "out/pipe"], working_directory=_WORK, timeout=_EXEC_TIMEOUT
            )
            # Asserted, not skipped. `mkfifo` is a stated requirement of this harness the same
            # way `ln` is of PosixGuestSubject, which raises rather than skipping when it is
            # missing; an image that cannot plant the entry should stop the suite loudly.
            assert planted.exit_code == 0, (
                f"could not plant a fifo in the guest (exit {planted.exit_code}): "
                f"{planted.stderr.strip()}"
            )

            entry = await live.sandbox.stat_file("out/pipe", working_directory=_WORK)
            assert entry is not None, "the service did not report the fifo at all"
            # The premise, and a tripwire on it: a fifo indistinguishable from a regular file
            # is *why* the timeout is the only defence. `_stat_from_payload` can return only
            # SYMLINK, DIRECTORY or FILE, so this cannot come back as OTHER however the service
            # answers — if the payload ever grows a way to say "fifo", that helper is where it
            # would have to be read, and this assertion is what fails first.
            assert entry.kind is EntryKind.FILE

            monkeypatch.setattr(live.sandbox, "_read_timeout", _FIFO_READ_TIMEOUT)
            with pytest.raises(TimeoutError):
                await live.sandbox.read_file("out/pipe", working_directory=_WORK, max_bytes=1 << 20)

        live.run(scenario())

    def test_a_non_normalized_working_directory_confines_the_same_way(self, live):
        """`/maf-sandbox/work/../work` is the same directory and a different string.

        Confinement compares guest paths, so a caller passing an unnormalized working directory
        must not widen what a relative path can reach.
        """

        async def scenario() -> None:
            await live.sandbox.write_file(
                f"{_WORK}/out/plain.txt", b"plain\n", working_directory=_WORK
            )
            odd = f"{_WORK}/../work"

            entry = await live.sandbox.stat_file("out/plain.txt", working_directory=odd)
            assert entry is not None
            assert entry.kind is EntryKind.FILE

            # ValueError is what `confine_resolve_guest_path` raises; the pull surface translates it to
            # SandboxOutputNotConfined only above this layer, so a backend call sees the bare
            # one. Asserting the type matters: a FileNotFoundError here would mean the path was
            # accepted and merely missed, which is a refusal that never happened.
            with pytest.raises(ValueError):
                await live.sandbox.read_file(
                    "../../etc/hostname", working_directory=odd, max_bytes=1 << 20
                )

        live.run(scenario())


class TestWhetherThisBackendCouldServeHostTools:
    """Measures the one thing `Capability.HOST_TOOLS` would be a claim about here (#365).

    That capability is the only member of the enum with no backend method behind it: the
    transport is composed by the kind out of `exec`, `write_file`, `stat_file` and `read_file`,
    all covered by capabilities this backend already declares. What a backend would be adding is
    that its `exec` **detaches** — that a process started by one call outlives it and is still
    observable from the next — because `host_tool_calls_over_exec` is built on exactly that. The
    launcher returns immediately by design, and the appearance of the exit-code file is the only
    thing that tells the supervisor the run is over.

    This ran before the backend declared anything, to answer whether ACAS *could* — against the
    service rather than against a reading of the SDK, on the shared sandbox so it bills nothing
    extra. It passed, and #417 turned that answer into the declaration, so this is now the
    evidence the claim rests on: if a session stops keeping the process, the capability comes
    off rather than being reworded.
    """

    def test_the_guest_has_what_the_launcher_needs(self, live: _Live):
        """What the shipped `launcher_script` runs on, and nothing more.

        Deliberately not the interpreter: `launcher_script` takes that as a parameter, so which
        one a guest needs is the kind's requirement — codeact wants `python3` for its shim —
        and asserting it here would fail a backend over something `HOST_TOOLS` does not claim.
        A separate probe from the one below so a failure says which assumption broke.
        """
        wanted = "sh nohup printf mv"

        async def scenario():
            # The work directory is not in the image; the real flow creates it by writing the
            # program before it execs anything, so do the same rather than depend on some
            # earlier test in this module having left it behind.
            await live.sandbox.write_file(f"{_WORK}/probe/.keep", "", working_directory=_WORK)
            return await live.sandbox.exec(
                f'for t in {wanted}; do command -v "$t" >/dev/null || echo "$t"; done',
                working_directory=_WORK,
                timeout=_EXEC_TIMEOUT,
            )

        result = live.run(scenario())
        assert result.exit_code == 0, result.stderr
        assert result.stdout.split() == [], (
            f"the image is missing {result.stdout.split()}, so the shipped launcher cannot run "
            f"here even if exec detaches"
        )

    def test_a_detached_program_outlives_the_exec_that_started_it(self, live: _Live):
        """The real `launcher_script`, not an approximation of it, so this measures what would
        actually ship.

        Two facts, and only the pair discriminates. The exit marker must be **absent** when the
        launcher's exec returns — otherwise the exec waited for the program and the transport
        would deadlock against a supervisor that has not started — and it must **appear**
        afterwards, which is the survival this whole question is about.

        The program is shell rather than Python: whether `exec` detaches is a property of
        the backend, and pinning it to the interpreter the shim happens to need would
        report an image without Python as a backend that cannot detach. What the image
        must carry is the probe above. A session that resets
        between calls passes the first and fails the second.
        """
        layout = guest_run_layout(f"{_WORK}/{uuid.uuid4().hex[:12]}")
        # Comfortably longer than this control plane's per-call latency, so "the exec waited"
        # and "the exec detached" cannot be confused by a slow round trip; short enough to keep
        # the billable sandbox brief.
        program_seconds = 10

        async def scenario() -> None:
            await live.sandbox.write_file(
                layout.program,
                f"sleep {program_seconds}\necho the program finished\n",
                working_directory=_WORK,
            )
            await live.sandbox.write_file(
                layout.launcher,
                launcher_script(layout, interpreter="sh"),
                working_directory=_WORK,
            )

            started = asyncio.get_running_loop().time()
            launched = await live.sandbox.exec(
                f"sh {layout.launcher}", working_directory=_WORK, timeout=_EXEC_TIMEOUT
            )
            returned_after = asyncio.get_running_loop().time() - started
            assert launched.exit_code == 0, launched.stderr

            early = await live.sandbox.stat_file(layout.exit_code, working_directory=_WORK)
            assert early is None, (
                f"the launcher's exec returned after {returned_after:.1f}s with the run already "
                f"over, so it waited for the program instead of detaching — the supervisor "
                f"would never see the program start"
            )

            deadline = asyncio.get_running_loop().time() + program_seconds + 30
            entry = None
            while asyncio.get_running_loop().time() < deadline:
                entry = await live.sandbox.stat_file(layout.exit_code, working_directory=_WORK)
                if entry is not None:
                    break
                await asyncio.sleep(1.0)

            assert entry is not None, (
                f"no exit marker after {program_seconds + 30}s: the detached program did not "
                f"survive the exec that started it, so this backend cannot serve HOST_TOOLS "
                f"over the shipped transport"
            )
            code = await live.sandbox.read_file(
                layout.exit_code, working_directory=_WORK, max_bytes=64
            )
            assert code.decode().strip() == "0", f"the program did not end cleanly: {code!r}"

            # The marker alone only proves the launcher reached its last line. This proves the
            # program itself ran to completion behind it.
            output = await live.sandbox.read_file(
                layout.output, working_directory=_WORK, max_bytes=1 << 16
            )
            assert output.decode().strip() == "the program finished", output

        live.run(scenario())


# ---------------------------------------------------------------------------
# The other image namespace — what the service prebuilt, which nobody imports
# ---------------------------------------------------------------------------

#: A name the service provides to every sandbox group, no import and no registry involved.
#: Overridable so a group that has lost this one can still run the suite, but the default is
#: deliberately the image the CodeAct kind wants: if Microsoft retires it, that is worth a red
#: run rather than a silent fallback to something without an interpreter.
_PREBUILT = os.environ.get("MAF_SANDBOX_ACAS_E2E_PREBUILT", "python-3.13")


class _ScopedRecoveryClient:
    """Limit the live recovery probe to the sandbox it created."""

    def __init__(self, client: Any, *, scope: str, thread_id: str) -> None:
        self._client = client
        self._labels = {"scope": scope, "thread": thread_id}

    def list_sandboxes(self):
        return self._client.list_sandboxes(labels=self._labels)

    def get_sandbox(self, sandbox_id: str):
        return self._client.get_sandbox(sandbox_id)

    def get_sandbox_client(self, sandbox_id: str):
        return self._client.get_sandbox_client(sandbox_id)


async def _create_labelled_sandbox_without_lifecycle(
    backend: AcasSandboxBackend, key: SandboxKey, spec: SandboxSpec
) -> str:
    from maf_sandbox_acas._backend import _sandbox_labels
    from maf_sandbox_acas._images import resolve_prebuilt_image_name

    async with backend._client_pool.lease(default_binding()) as gc:
        disk = await resolve_prebuilt_image_name(gc, spec.image or "")
        poller = await gc.begin_create_sandbox(
            disk=disk,
            labels=_sandbox_labels(key, spec),
            egress_policy=backend._egress_policy(spec),
        )
        created = await poller.result()
        return created.sandbox_id


class TestBootingAnImageTheServiceProvides:
    """A bare name reaches the catalogue, and the sandbox it boots is usable (#412).

    Everything else about this namespace can be checked against the SDK — which keyword carries
    which source, that the two are mutually exclusive, what the wire body looks like. What only
    the service can say is that a name with no registry and no tag boots at all, and that is the
    whole claim the feature rests on, so it is measured here rather than reasoned about.

    This costs **one more billable sandbox per live run** than the suite used to. That is the
    price of the claim being evidence: the alternative is a unit test asserting that the backend
    passes `disk=`, which would keep passing if the service stopped accepting it.
    """

    @pytest.fixture(scope="class")
    def prebuilt(self, loop):
        backend = AcasSandboxBackend(_config())
        scope = f"e2e-prebuilt-{uuid.uuid4()}"
        key = _key(scope)
        spec = SandboxSpec(kind="e2e-prebuilt", image=_PREBUILT)
        try:
            # Inside the guard for the reason the shared fixture gives: a create that returns
            # and then fails leaves a running microVM whose id this process never learned, and
            # dispose_scope is what finds it by label.
            sandbox = loop.run_until_complete(backend.acquire(key, spec))
            yield _Live(loop, backend, key, spec, sandbox)
        finally:
            loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
            loop.run_until_complete(backend.aclose())

    def test_the_catalogue_holds_the_name_this_suite_asks_for(self, loop):
        """A control-plane listing, so it costs nothing and separates two failures.

        If this passes and the boot below fails, the name was right and the create was wrong.
        If this fails, the catalogue moved and no amount of backend code would have helped.
        """
        from maf_sandbox_acas._images import resolve_prebuilt_image_name

        backend = AcasSandboxBackend(_config())

        async def scenario():
            # Inside the coroutine: the group client is cached per *running* loop, because an
            # azure-core async client binds its transport to the loop that built it. Asking for
            # one from synchronous code raises rather than quietly building a second.
            async with backend._client_pool.lease(default_binding()) as gc:
                return await resolve_prebuilt_image_name(gc, _PREBUILT)

        try:
            resolved = loop.run_until_complete(scenario())
        finally:
            loop.run_until_complete(backend.aclose())
        assert resolved == _PREBUILT

    def test_a_bare_name_boots_a_sandbox_that_runs_commands(self, prebuilt: _Live):
        """The claim itself: no import, no registry, and a live guest at the end of it."""
        result = prebuilt.run(
            prebuilt.sandbox.exec("echo booted", working_directory="/", timeout=_EXEC_TIMEOUT)
        )
        assert result.exit_code == 0, result.stderr
        assert result.stdout.strip() == "booted"

    def test_the_python_image_carries_the_interpreter_codeact_names(self, prebuilt: _Live):
        """Why this namespace is worth reaching: it retires #302's import prerequisite.

        Skipped rather than failed when the suite is pointed at some other prebuilt name — the
        interpreter is a property of `python-3.13`, not of the namespace.
        """
        if not _PREBUILT.startswith("python-"):
            pytest.skip(f"{_PREBUILT} is not one of the Python images")
        result = prebuilt.run(
            prebuilt.sandbox.exec("python3 --version", working_directory="/", timeout=_EXEC_TIMEOUT)
        )
        assert result.exit_code == 0, result.stderr
        assert result.stdout.strip().startswith("Python 3."), result.stdout


class TestMissingLifecycleRecovery:
    """The recovery script's live claim: a labelled sandbox missing auto-delete can be repaired."""

    def test_recovery_installs_and_verifies_auto_delete(self, loop):
        backend = AcasSandboxBackend(_config())
        scope = f"e2e-recovery-{uuid.uuid4()}"
        key = _key(scope)
        spec = SandboxSpec(kind="e2e-recovery", image=_PREBUILT)

        async def scenario():
            sandbox_id = await _create_labelled_sandbox_without_lifecycle(backend, key, spec)
            try:
                async with backend._client_pool.lease(default_binding()) as gc:
                    group = _ScopedRecoveryClient(gc, scope=scope, thread_id="thread-1")
                    result = await recovery.recover_lifecycle_policies(
                        group,
                        policy=recovery.RecoveryPolicy(
                            fresh_for=timedelta(seconds=1),
                            stopped_for=timedelta(days=1),
                            max_age=None,
                        ),
                        apply=True,
                        now=datetime.now(UTC) + timedelta(minutes=10),
                    )
                    assert result.failures == [], result
                    assert result.already_absent == [], result
                    assert result.installed == [sandbox_id], result
                    assert result.verified == [sandbox_id], result
                    assert result.deleted == [], result
            finally:
                await backend.dispose_scope(scope, "thread-1")

        try:
            loop.run_until_complete(scenario())
        finally:
            loop.run_until_complete(backend.aclose())


# ---------------------------------------------------------------------------
# The image nothing else in this suite runs — one whose guest is not root
# ---------------------------------------------------------------------------

#: A `repository:tag` imported into the group whose `USER` is not root. Unset for almost every
#: deployment, and the leg skips: every sample and every other sandbox in this module runs a
#: root image, which is why nothing surfaced #722 until a probe went looking for it.
_NONROOT_IMAGE = os.environ.get("MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE")


class TestReadSurfaceResidual:
    """Measure a controlled guest swap after the real service answers the path check."""

    @pytest.fixture(scope="class", params=["root", "nonroot"])
    def read_surface(self, request, loop):
        image = _IMAGE if request.param == "root" else _NONROOT_IMAGE
        if not image:
            pytest.skip(f"needs the configured {request.param} ACAS live image")
        backend = AcasSandboxBackend(_config())
        key = _key(f"e2e-read-window-{uuid.uuid4()}")
        spec = SandboxSpec(
            kind="read-window",
            image=image,
            work_dir="/tmp",
            requires=frozenset({Capability.EXEC}),
        )
        try:
            sandbox = loop.run_until_complete(backend.acquire(key, spec))
            live = _Live(loop, backend, key, spec, sandbox)
            identity = live.run(sandbox.exec("id -u", working_directory="/", timeout=30))
            assert identity.exit_code == 0
            assert (identity.stdout.strip() == "0") == (request.param == "root")
            yield live, request.param
        finally:
            try:
                loop.run_until_complete(_drains_to_empty(backend, key.scope))
            finally:
                loop.run_until_complete(backend.aclose())

    def test_the_nonroot_output_gate_is_functional_not_a_read_authority_proof(self, read_surface):
        live, principal = read_surface
        collecting = replace(live.spec, requires=frozenset({Capability.EXEC, Capability.FILES_OUT}))
        if principal == "nonroot":
            with pytest.raises(SandboxCapabilityNotSupported):
                live.run(live.backend.acquire(live.key, collecting))
        else:
            assert live.run(live.backend.acquire(live.key, collecting)).instance_id == (
                live.sandbox.instance_id
            )

    @pytest.mark.parametrize("operation", ["read-parent", "read-final", "stat", "list"])
    def test_the_native_operation_can_return_a_target_outside_the_checked_directory(
        self, read_surface, monkeypatch, operation
    ):
        live, principal = read_surface
        sandbox = live.sandbox
        root = f"/tmp/maf-read-window-{uuid.uuid4().hex}"
        working = f"{root}/checked"
        outside = f"{root}/outside"
        foreign = b"private read-window fixture"
        path = (
            "sub/child.txt"
            if operation in ("read-parent", "stat")
            else ("plain.txt" if operation == "read-final" else "sub")
        )
        checked = f"{working}/plain.txt" if operation == "read-final" else f"{working}/sub"
        target = f"{outside}/child.txt" if operation == "read-final" else outside
        original = sandbox._stat_guest
        swapped = False

        async def command(script):
            result = await sandbox.exec(script, working_directory="/", timeout=30)
            assert result.exit_code == 0, result.stderr
            return result

        async def swap_after_stat(guest_path, relative):
            nonlocal swapped
            payload = await original(guest_path, relative)
            if guest_path == checked and not swapped:
                await command(
                    f"mv -- {shlex.quote(checked)} {shlex.quote(checked + '-saved')} && "
                    f"ln -s -- {shlex.quote(target)} {shlex.quote(checked)}"
                )
                swapped = True
            return payload

        async def scenario():
            await command(f"mkdir -p -- {shlex.quote(working + '/sub')}")
            async with sandbox.client_lease():
                await sandbox._sc.write_file(f"{working}/sub/child.txt", b"in")
                await sandbox._sc.write_file(f"{working}/plain.txt", b"in")
                await sandbox._sc.write_file(f"{outside}/child.txt", foreign, mode="600")
            guest_read = await sandbox.exec(
                ["cat", f"{outside}/child.txt"], working_directory="/", timeout=30
            )
            if principal == "nonroot":
                assert guest_read.exit_code != 0 and not guest_read.stdout_bytes
            else:
                assert guest_read.exit_code == 0 and guest_read.stdout_bytes == foreign
            monkeypatch.setattr(sandbox, "_stat_guest", swap_after_stat)
            if operation.startswith("read"):
                assert (
                    await sandbox.read_file(path, working_directory=working, max_bytes=100)
                    == foreign
                )
            elif operation == "stat":
                entry = await sandbox.stat_file(path, working_directory=working)
                assert entry is not None and entry.kind is EntryKind.FILE
                assert entry.path == path and entry.size_bytes == len(foreign)
            else:
                entries = await sandbox.list_dir(path, working_directory=working)
                assert [(entry.path, entry.size_bytes) for entry in entries] == [
                    ("sub/child.txt", len(foreign))
                ]
            assert swapped
            if operation.startswith("read"):
                monkeypatch.setattr(sandbox, "_stat_guest", original)
                with pytest.raises(SandboxTransferCapExceeded):
                    await sandbox.read_file(
                        f"{outside}/child.txt", working_directory=outside, max_bytes=2
                    )

        live.run(scenario())


@pytest.mark.parametrize(
    "image", [_PREBUILT, _IMAGE, _NONROOT_IMAGE], ids=["prebuilt", "imported", "nonroot"]
)
def test_acquire_prepares_base_before_exec_and_repairs_warm_reuse(loop, image):
    if not image:
        pytest.skip("needs the corresponding ACAS E2E image")

    backend = AcasSandboxBackend(_config())
    scope = f"e2e-acquire-work-dir-{uuid.uuid4()}"
    key = _key(scope)
    spec = SandboxSpec(
        kind="e2e-acquire-work-dir",
        image=image,
        work_dir=f"/maf-sandbox/acquire-{uuid.uuid4().hex}/nested",
        requires=frozenset({Capability.EXEC}),
    )
    nonroot = image == _NONROOT_IMAGE

    async def scenario() -> None:
        if nonroot:
            with pytest.raises(PermissionError):
                await backend.acquire(key, spec)
            return

        sandbox = await backend.acquire(key, spec)
        ran = await sandbox.exec("pwd", working_directory=spec.work_dir, timeout=_EXEC_TIMEOUT)
        assert ran.exit_code == 0, ran.stderr
        assert ran.stdout.strip() == spec.work_dir

        await sandbox.write_file(f"{spec.work_dir}/marker", "kept", working_directory=spec.work_dir)
        warm = await backend.acquire(key, spec)
        assert warm.instance_id == sandbox.instance_id
        kept = await warm.exec("cat marker", working_directory=spec.work_dir, timeout=_EXEC_TIMEOUT)
        assert kept.exit_code == 0, kept.stderr
        assert kept.stdout == "kept"

        async with backend._client_pool.lease(default_binding()) as gc:
            sc = gc.get_sandbox_client(sandbox.sandbox_id)
            await sc.delete_file(spec.work_dir, recursive=True)
        assert await warm.stat_file(spec.work_dir, working_directory=spec.work_dir) is None

        repaired = await backend.acquire(key, spec)
        assert repaired.instance_id == sandbox.instance_id
        ran = await repaired.exec("pwd", working_directory=spec.work_dir, timeout=_EXEC_TIMEOUT)
        assert ran.exit_code == 0, ran.stderr
        assert ran.stdout.strip() == spec.work_dir

    try:
        loop.run_until_complete(scenario())
    finally:
        try:
            loop.run_until_complete(_drains_to_empty(backend, scope))
        finally:
            loop.run_until_complete(backend.aclose())


class TestAnImageWhoseGuestIsNotRoot:
    """The acquire-time gate, and the wall it rests on, against the service (#722, #950, #1339).

    The fixture uses a missing base beneath ``/tmp`` to exercise guest-authority creation
    under a writable parent. A separate acquire checks refusal under a root-owned parent.

    Costs **two more billable sandboxes** when the environment names such an image, and nothing
    otherwise: the fixture's, and one `test_a_cold_refusal_deletes_the_sandbox_it_had_to_create`
    creates on a backend of its own. The refusals below pay for neither, because the fixture's
    acquire already left an image-level hint and that is what the refusal running before a
    create reads — which is why the cold path, on a backend with no hint yet, cannot borrow
    the fixture's sandbox. The compatibility result is per sandbox; the hint is only what
    spares a second workload a create.
    """

    @pytest.fixture(scope="class")
    def nonroot(self, loop):
        if not _NONROOT_IMAGE:
            pytest.skip(
                "needs MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE — a repository:tag imported into the "
                "sandbox group whose USER is not root"
            )
        backend = AcasSandboxBackend(_config())
        scope = f"e2e-nonroot-{uuid.uuid4()}"
        key = _key(scope)
        spec = SandboxSpec(
            kind="e2e-nonroot",
            image=_NONROOT_IMAGE,
            work_dir=f"/tmp/maf-sandbox-nonroot-{uuid.uuid4().hex}/nested",
            requires=frozenset({Capability.EXEC}),
        )
        try:
            # Inside the guard for the reason the shared fixture gives.
            sandbox = loop.run_until_complete(backend.acquire(key, spec))
            yield _Live(loop, backend, key, spec, sandbox)
        finally:
            loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
            loop.run_until_complete(backend.aclose())

    def test_the_guest_can_use_the_prepared_base(self, nonroot: _Live):
        result = nonroot.run(
            nonroot.sandbox.exec(
                ["sh", "-c", "printf prepared > marker && cat marker"],
                working_directory=nonroot.spec.work_dir,
                timeout=_EXEC_TIMEOUT,
            )
        )
        assert result.exit_code == 0, result.stderr
        assert result.stdout == "prepared"

    def test_the_image_this_leg_names_really_is_someone_elses(self, nonroot: _Live):
        """The control. Pointed at a root image, everything below would pass for free."""
        answered = nonroot.run(
            nonroot.sandbox.exec("id -u", working_directory="/", timeout=_EXEC_TIMEOUT)
        )
        assert answered.exit_code == 0, answered.stderr
        assert answered.stdout.strip() != "0", (
            "MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE names an image whose guest is root, so this "
            "leg would assert nothing"
        )

    def test_the_guest_cannot_create_under_the_root_owned_tree(self, nonroot: _Live):
        """The wall the acquire-time refusal rests on (#722, #1339).

        ``/`` is root-owned, so the guest cannot make ``/maf-sandbox`` — which is why
        guest-authority preparation refuses a base there rather than letting the file plane
        mint it root-owned. The acquire-time refusal itself is covered by
        ``test_acquire_prepares_base_before_exec_and_repairs_warm_reuse[nonroot]``; this proves
        the guest really lacks the authority the old host-plane creation stood in for, so the
        refusal is denying a reach the guest never had.
        """
        probe = f"/maf-sandbox-probe-{uuid.uuid4().hex}"
        made = nonroot.run(
            nonroot.sandbox.exec(["mkdir", probe], working_directory="/", timeout=_EXEC_TIMEOUT)
        )
        assert made.exit_code != 0, "the guest created under /, so this image's guest is root"
        absent = nonroot.run(
            nonroot.sandbox.exec(
                ["test", "!", "-e", probe], working_directory="/", timeout=_EXEC_TIMEOUT
            )
        )
        assert absent.exit_code == 0, "the guest created the directory after all"

    def test_a_workload_collecting_outputs_is_refused_at_acquire(self, nonroot: _Live):
        """The fixture's failed removal compatibility result refuses before another create."""
        from maf_sandbox import SandboxCapabilityNotSupported

        collecting = SandboxSpec(
            kind="e2e-nonroot-outputs",
            image=_NONROOT_IMAGE,
            work_dir=_WORK,
            requires=frozenset({Capability.EXEC, Capability.FILES_OUT}),
        )

        with pytest.raises(SandboxCapabilityNotSupported, match="files_out"):
            nonroot.run(nonroot.backend.acquire(nonroot.key, collecting))

    def test_a_workload_that_deletes_is_refused_at_acquire(self, nonroot: _Live):
        """A failed removal check refuses deletion before the workload runs."""
        from maf_sandbox import SandboxCapabilityNotSupported

        deleting = SandboxSpec(
            kind="e2e-nonroot-delete",
            image=_NONROOT_IMAGE,
            work_dir=_WORK,
            requires=frozenset({Capability.EXEC, Capability.FILES_DELETE}),
        )

        with pytest.raises(SandboxCapabilityNotSupported) as refusal:
            nonroot.run(nonroot.backend.acquire(nonroot.key, deleting))

        assert "did not demonstrate removal" in str(refusal.value), str(refusal.value)

    def test_a_cold_refusal_deletes_the_sandbox_it_had_to_create(
        self, loop, nonroot: _Live, caplog
    ):
        """A refusal that had to create a sandbox to reach its verdict still deletes it.

        Needs a backend of its own: the memo is per instance, so the fixture's has already
        probed and could not reach the cold path. The create is asserted rather than assumed —
        every other check here is equally true of a run that created nothing.
        """
        from maf_sandbox import SandboxCapabilityNotSupported

        cold = AcasSandboxBackend(_config())
        scope = f"e2e-nonroot-cold-{uuid.uuid4()}"
        key = _key(scope)
        collecting = SandboxSpec(
            kind="e2e-nonroot-cold",
            image=_NONROOT_IMAGE,
            work_dir=_WORK,
            requires=frozenset({Capability.EXEC, Capability.FILES_OUT}),
        )

        async def scenario() -> None:
            with pytest.raises(SandboxCapabilityNotSupported, match="files_out"):
                await cold.acquire(key, collecting)

            # The service accepted the delete: `_undeleted` is where an id whose delete failed
            # is kept, so an empty record is the backend saying the removal landed. Asserted
            # before the listing because it carries no eventual-consistency race.
            assert cold._registry == {}
            assert cold._undeleted == {}

            # And it really went away. Polled, not asserted once: `_delete` starts the deletion
            # without awaiting the poller, so a sandbox still terminating is legitimately still
            # listed. Read-only — a purge here would delete the very leak it is looking for.
            async with cold._client_pool.lease(default_binding()) as gc:
                for _ in range(10):
                    left = await cold._list_thread_sandbox_ids(gc, scope, "thread-1")
                    if left == []:
                        return
                    await asyncio.sleep(6.0)
                raise AssertionError(f"{scope} still has sandboxes: a refused acquire leaked one")

        try:
            # On the loop rather than through `nonroot.run`: every call below is `cold`'s, and
            # resuming the fixture's own sandbox for them would log a reuse into this capture.
            with caplog.at_level(logging.INFO, logger="maf_sandbox_acas"):
                loop.run_until_complete(scenario())
            created = [
                r.getMessage() for r in caplog.records if "sandbox created" in r.getMessage()
            ]
            released = [
                r.getMessage() for r in caplog.records if "sandbox released" in r.getMessage()
            ]
            assert len(created) == 1, f"the refusal created no sandbox: {caplog.text}"
            assert len(released) == 1, f"the sandbox it created was not released: {caplog.text}"
            # `sandbox released` is logged only where `_delete` reported no failure, so the
            # pair naming one id is the service agreeing that the removal landed.
            assert _logged_sandbox_id(created[0]) == _logged_sandbox_id(released[0])
        finally:
            # Belt and braces: if the assertions above failed, something is still running.
            loop.run_until_complete(cold.dispose_scope(scope, "thread-1"))
            loop.run_until_complete(cold.aclose())

    def test_an_alternate_writable_directory_accepts_the_write(self, nonroot: _Live):
        planted = f"/tmp/given-{uuid.uuid4().hex}.txt"
        nonroot.run(nonroot.sandbox.write_file(planted, "in\n", working_directory="/tmp"))
        removed = nonroot.run(
            nonroot.sandbox.exec(
                ["rm", "--", planted], working_directory="/", timeout=_EXEC_TIMEOUT
            )
        )
        assert removed.exit_code == 0, removed.stderr

    def test_warm_write_refuses_a_parent_swapped_to_a_protected_target(
        self, nonroot: _Live, monkeypatch
    ):
        from maf_sandbox.paths import confine_resolve_guest_write_path

        from maf_sandbox_acas import _backend

        token = uuid.uuid4().hex
        directory = f"/tmp/maf-write-{token}"
        leaf = f"maf-write-protected-{token}"
        protected = f"/etc/{leaf}"
        original = confine_resolve_guest_write_path
        swapped = False

        async def scenario():
            nonlocal swapped
            guest = nonroot.sandbox
            prepared = await guest.exec(
                ["mkdir", "-p", f"{directory}/parent"],
                working_directory="/",
                timeout=_EXEC_TIMEOUT,
            )
            assert prepared.exit_code == 0, prepared.stderr
            async with guest.client_lease():
                await guest._sc.write_file(protected, b"protected", create_dirs=True)
            identity = await guest.exec("id -u", working_directory="/", timeout=_EXEC_TIMEOUT)
            assert identity.stdout.strip() != "0"
            owner = await guest.exec(
                ["stat", "-c", "%u", protected], working_directory="/", timeout=_EXEC_TIMEOUT
            )
            assert owner.exit_code == 0 and owner.stdout.strip() == "0"
            warm = await nonroot.backend.acquire(
                nonroot.key, replace(nonroot.spec, requires=frozenset({Capability.FILES_IN}))
            )
            assert warm.instance_id == guest.instance_id

            async def swap_after_check(stat, path, working_directory):
                nonlocal swapped
                checked = await original(stat, path, working_directory)
                result = await guest.exec(
                    ["sh", "-c", f"rmdir {directory}/parent && ln -s /etc {directory}/parent"],
                    working_directory="/",
                    timeout=_EXEC_TIMEOUT,
                )
                assert result.exit_code == 0, result.stderr
                swapped = True
                return checked

            monkeypatch.setattr(_backend, "confine_resolve_guest_write_path", swap_after_check)
            with pytest.raises(PermissionError):
                await warm.write_file(f"parent/{leaf}", b"overwrite", working_directory=directory)
            assert swapped
            async with guest.client_lease():
                assert await guest._sc.read_file(protected) == b"protected"

        nonroot.run(scenario())


class TestTheWriteRoadOnAGuestThatCanWrite:
    """A write that runs as the guest, and what a swapped parent then costs (#1131, #456).

    One more billable sandbox where the environment names a non-root image, and none otherwise.
    It needs a base the *guest* can write into, which `/maf-sandbox/work` is not — the file
    plane creates it root-owned — so this one is based on `/tmp`, which every Linux image ships
    world-writable and which therefore exists before any plane call. That is the shape where
    the residual is live: the guest owns directories on the path and can swap them.
    """

    @pytest.fixture(scope="class")
    def writing(self, loop):
        if not _NONROOT_IMAGE:
            pytest.skip("needs MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE")
        backend = AcasSandboxBackend(_config())
        scope = f"e2e-write-road-{uuid.uuid4()}"
        key = _key(scope)
        spec = SandboxSpec(
            kind="e2e-write-road",
            image=_NONROOT_IMAGE,
            work_dir="/tmp",
            requires=frozenset({Capability.EXEC, Capability.FILES_IN}),
        )
        try:
            sandbox = loop.run_until_complete(backend.acquire(key, spec))
            yield _Live(loop, backend, key, spec, sandbox)
        finally:
            loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
            loop.run_until_complete(backend.aclose())

    def test_the_image_runs_as_nonroot(self, writing: _Live):
        """Require a non-root guest so protected-target refusals test an authority difference."""
        answered = writing.run(
            writing.sandbox.exec("id -u", working_directory="/tmp", timeout=_EXEC_TIMEOUT)
        )
        assert answered.stdout.strip() != "0", "this image's guest is root, so nothing is bounded"

    def test_a_write_lands_guest_owned(self, writing: _Live):
        """What the reach rule asks of a write: the guest program can change what it got."""
        planted = f"/tmp/given-{uuid.uuid4().hex[:12]}.txt"
        writing.run(writing.sandbox.write_file(planted, "in\n", working_directory="/tmp"))

        answered = writing.run(
            writing.sandbox.exec(
                [
                    "sh",
                    "-c",
                    f'stat -c %u -- "{planted}"; : >> "{planted}" && rm -f -- "{planted}"',
                ],
                working_directory="/tmp",
                timeout=_EXEC_TIMEOUT,
            )
        )
        assert answered.exit_code == 0, answered.stderr
        assert (
            answered.stdout.strip()
            == writing.run(
                writing.sandbox.exec("id -u", working_directory="/tmp", timeout=_EXEC_TIMEOUT)
            ).stdout.strip()
        ), "the write landed as someone the guest program is not"

    def test_a_write_the_guest_could_not_have_made_is_refused(self, writing: _Live):
        """What a won race costs, reached without racing for it.

        A swapped parent sends a write somewhere the confinement check never saw; what that
        somewhere costs is decided by the principal running the write, not by the swap. So the
        assertion is about the principal, and `/etc` is a destination reached here by an
        absolute working directory rather than by winning a race — a race probe can show the
        window exists and never that it is closed, which is the wrong shape for a gate.

        The control matters as much as the refusal: the data plane puts bytes in `/etc` on this
        very sandbox, so the refusal below is the road's and not the service declining
        everything.
        """
        control = f"/etc/maf-1131-control-{uuid.uuid4().hex[:12]}"

        async def plant_control():
            async with writing.sandbox.client_lease():
                await writing.sandbox._sc.write_file(control, b"the plane reaches here\n")

        writing.run(plant_control())
        reached = writing.run(
            writing.sandbox.exec(
                ["stat", "-c", "%u", control], working_directory="/tmp", timeout=_EXEC_TIMEOUT
            )
        )
        assert reached.exit_code == 0 and reached.stdout.strip() == "0", reached.stderr

        refused = f"/etc/maf-1131-{uuid.uuid4().hex[:12]}"
        with pytest.raises(PermissionError):
            writing.run(writing.sandbox.write_file(refused, "host\n", working_directory="/etc"))

        absent = writing.run(
            writing.sandbox.exec(
                ["sh", "-c", f'test -e "{refused}" && echo landed || echo absent'],
                working_directory="/tmp",
                timeout=_EXEC_TIMEOUT,
            )
        )
        assert absent.stdout.strip() == "absent", f"host-authority bytes reached {refused}"


#: What `begin_stop` polls for and what `ensure_running` resumes from. The probe below needs
#: one of these rather than merely "not running": a `Starting` sandbox still serves the data
#: plane, and a `Failed` one serves nothing a resume can recover.
_STOPPED_STATES = frozenset({"stopped", "suspended", "idle"})


class TestComingBackToTheSharedSandbox:
    """Return to the shared sandbox once the service has stopped it (#1097).

    The precondition is the stopped state, not this test producing it: the idle gap above can
    leave the sandbox already down, and `begin_stop` answers 409 for one that is not running.
    So the state is read, stopped only where it is still running, and asserted either way —
    asserting it is what stops this passing over a sandbox that never stopped.

    It adds no sandbox, and belongs ahead of the probe classes below, which depend on its answer.
    """

    def test_a_stopped_sandbox_is_resumed_rather_than_replaced(self, loop, live):
        sandbox_id = live.sandbox.sandbox_id

        async def the_state_the_calls_below_meet() -> str:
            # Past the backend, as `service_link_delete` above does: this backend offers no
            # way to stop a sandbox, and the code under test must not set up its own probe.
            async with live.sandbox.client_lease():
                client = live.sandbox._sc
                state = (await client.get()).state or ""
                if state.lower() != "running":
                    return state
                poller = await client.begin_stop()
                await poller.result()
                # Read back rather than taken from the poller: what the calls below run into is the
                # service's own answer about this sandbox, and a poller that resolved to nothing
                # would let the rest of this test pass having stopped nothing.
                return (await client.get()).state or ""

        state = loop.run_until_complete(the_state_the_calls_below_meet())
        assert state.lower() in _STOPPED_STATES, f"the sandbox is not stopped: {state!r}"

        # Freezing the guest is what closes docker's check-then-act window around its three
        # `cp` members (#1130), and suspension is this service's nearest analogue. It cannot be
        # used that way, and this is where that is measured rather than assumed (#1131): the
        # data plane answers a stopped sandbox 409 `GlobalSandboxNotRunning` and serves nothing.
        # Read through the SDK client, past the backend, because `_Live.run` resumes first.
        from azure.core.exceptions import HttpResponseError

        async def assert_stopped_file_operations_are_refused():
            async with live.sandbox.client_lease():
                client = live.sandbox._sc
                for operation, path, args in (
                    (client.stat_file, f"{_WORK}/back.txt", ()),
                    (client.read_file, f"{_WORK}/back.txt", ()),
                    (client.write_file, f"{_WORK}/while-stopped.txt", (b"z",)),
                ):
                    with pytest.raises(HttpResponseError) as answered:
                        await operation(path, *args)
                    assert answered.value.status_code == 409, answered.value
                    assert "not running" in str(answered.value).lower(), answered.value

        loop.run_until_complete(assert_stopped_file_operations_are_refused())

        # A data-plane call, because that is the plane which refuses a stopped sandbox.
        planted = f"{_WORK}/resumed-{uuid.uuid4().hex[:12]}"
        live.run(live.sandbox.write_file(f"{planted}/back.txt", "back\n", working_directory=_WORK))
        read_back = live.run(
            live.sandbox.exec(
                ["cat", f"{planted}/back.txt"], working_directory=_WORK, timeout=_EXEC_TIMEOUT
            )
        )
        assert read_back.exit_code == 0, read_back.stderr
        assert read_back.stdout == "back\n"

        # The registry is where `acquire` records what it holds, so a replacement would be a
        # different id here, on a guest with none of the state the probes below assume.
        held = [entry.sandbox_id for entry in live.backend._registry.values()]  # noqa: SLF001
        assert held == [sandbox_id], "the shared sandbox was replaced rather than resumed"


@pytest.fixture(scope="module")
def reclaim_results(live):
    """One RECLAIM run, shared — mirrors `probe_results` and `files_in_results` above."""
    if assert_reclaim_conformance is None:
        pytest.skip("this maf-sandbox predates Sandbox.reclaim (< 0.23)")
    subject = _subject(live)
    try:
        return live.run(assert_reclaim_conformance(subject))
    except ValueError as refused:
        assert Capability.RECLAIM not in subject.capabilities
        assert "declares no RECLAIM" in str(refused)
        return refused


class TestReclaimAgainstTheRealService:
    """Assert the RECLAIM suite or its declaration gate across supported cores."""

    def test_the_reclaim_probes_come_back_clean(self, reclaim_results):
        results = reclaim_results
        if isinstance(results, ValueError):
            assert "declares no RECLAIM" in str(results)
            return
        assert results, "the RECLAIM conformance run returned no results"
        skipped = {result.probe.name: result.skipped for result in results if result.skipped}
        assert not skipped, f"probes skipped against declared reclaim: {skipped}"


class TestExecAgainstTheRealService:
    """The run surface's probes — quoting, exit codes, the working directory, the timeout bound.

    Keep this last on the shared sandbox: the timeout probe invalidates and disposes the
    instance, including concurrent guest commands. Further execution requires reacquisition;
    the fixture teardown can safely retry disposal.
    """

    def test_the_exec_probes_come_back_clean(self, live):
        results = live.run(assert_exec_conformance(_subject(live)))
        assert results, "the EXEC conformance run returned no results"
        skipped = {result.probe.name: result.skipped for result in results if result.skipped}
        assert not skipped, f"probes skipped against a backend that declares EXEC: {skipped}"


def _egress_spec():
    spec = _spec(
        requires=frozenset({Capability.EXEC}),
        egress=Egress.ALLOWLIST,
        egress_allow=(_EGRESS_ALLOWED_HOST,),
    )
    return replace(spec, image=os.environ.get("MAF_SANDBOX_ACAS_E2E_EGRESS_IMAGE") or spec.image)


@pytest.fixture(scope="module")
def live_allowlist(loop):
    """The module's fourth billable sandbox, with an allowlist, for the egress probe (#402).

    Separate from `live`, which is CLOSED: the egress probe needs a host the guest may reach and
    one it may not, which only an `ALLOWLIST` sandbox provides. The image the group imports must
    carry `curl`. Disposed by label in the `finally`, for the reason `live` documents.
    """
    backend = AcasSandboxBackend(_config())
    scope = f"e2e-egress-{uuid.uuid4()}"
    key = _key(scope)
    spec = _egress_spec()
    try:
        sandbox = loop.run_until_complete(backend.acquire(key, spec))
        yield _Live(loop, backend, key, spec, sandbox)
    finally:
        loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
        loop.run_until_complete(backend.aclose())


class TestEgressAgainstTheRealService:
    """Evidence this backend *enforces* its allowlist, not merely asks for it (#402).

    The deny is L7 here — a TLS-terminating proxy answers a denied host rather than the network
    being severed — so the shared probe asserts only the outcome an L3 and an L7 backend must
    share: the guest reaches an allowed host and not a denied one. Changed-policy checks own
    their acquisitions and assert the service's denial after explicit disposal and recreation.
    """

    def test_the_shared_egress_probe_comes_back_clean(self, live_allowlist):
        results = live_allowlist.run(
            assert_egress_conformance(
                _subject(live_allowlist),
                allowed_url=f"https://{_EGRESS_ALLOWED_HOST}/v2/",
                denied_url=_EGRESS_DENIED_URL,
                exec_timeout=_EXEC_TIMEOUT,
            )
        )
        assert results, "the egress conformance run returned no results"
        assert all(r.passed for r in results), [r.failure for r in results if r.failure]

    def test_policy_changes_refuse_until_the_kind_is_disposed(self, loop):
        from dataclasses import replace

        backend = AcasSandboxBackend(_config())
        router = SandboxRouter([backend])
        key = _key(f"e2e-egress-reuse-{uuid.uuid4()}")
        spec = _egress_spec()
        closed = replace(spec, egress=Egress.CLOSED, egress_allow=())

        async def request(sandbox):
            result = await sandbox.exec(
                [
                    "curl",
                    "-sS",
                    "-D",
                    "-",
                    "-o",
                    "/dev/null",
                    "-w",
                    "status:%{http_code}",
                    "--max-time",
                    "20",
                    f"https://{_EGRESS_ALLOWED_HOST}/v2/",
                ],
                working_directory="/",
                timeout=30,
            )
            assert result.exit_code == 0, result.stderr
            return result.stdout

        async def scenario():
            first = await router.acquire(key, spec)
            assert "status:200" in await request(first)
            equivalent = replace(spec, egress_allow=(_EGRESS_ALLOWED_HOST.upper(),))
            assert (await router.acquire(key, equivalent)).instance_id == first.instance_id
            for changed in (replace(spec, egress_allow=("pypi.org",)), closed):
                with pytest.raises(AcasEgressPolicyConflict, match="dispose_kind"):
                    await router.acquire(key, changed)
            assert (await router.acquire(key, spec)).instance_id == first.instance_id
            assert "status:200" in await request(first)
            assert await router.dispose_kind(key, spec.kind, timeout=60)
            replacement = await router.acquire(key, closed)
            assert replacement.instance_id != first.instance_id
            response = await request(replacement)
            assert "status:403" in response
            assert "x-deny-reason:" in response.lower()

        try:
            loop.run_until_complete(scenario())
        finally:
            loop.run_until_complete(_drains_to_empty(backend, key.scope))
            loop.run_until_complete(backend.aclose())


def test_instance_disposal_conforms_against_the_service(loop):
    from dataclasses import replace

    from azure.core.exceptions import ResourceNotFoundError
    from maf_sandbox.conformance import assert_instance_disposal_conformance

    creators = [AcasSandboxBackend(_config()), AcasSandboxBackend(_config())]
    disposer = AcasSandboxBackend(_config())
    key = _key(f"e2e-instance-{uuid.uuid4()}")
    spec = _spec()

    async def exists(identity):
        try:
            async with disposer._client_pool.lease(default_binding()) as gc:
                await gc.get_sandbox_client(identity).get()
        except ResourceNotFoundError:
            return False
        return True

    async def scenario():
        try:
            target = await creators[0].acquire(key, spec)
            same_kind = await creators[1].acquire(key, spec)
            other_kind = await creators[0].acquire(key, replace(spec, kind="sibling"))
            await assert_instance_disposal_conformance(
                disposer,
                key,
                spec.kind,
                target.instance_id,
                [same_kind.instance_id, other_kind.instance_id],
                exists,
            )
            replacement = await creators[0].acquire(key, spec)
            assert replacement.instance_id != target.instance_id
            assert (
                await disposer.dispose(key, kind=spec.kind, instance_id=target.instance_id) is None
            )
            assert await exists(replacement.instance_id)
            assert await exists(same_kind.instance_id) and await exists(other_kind.instance_id)
        finally:
            try:
                await disposer.dispose_scope(key.scope, key.thread_id)
            finally:
                for backend in [*creators, disposer]:
                    await backend.aclose()

    loop.run_until_complete(scenario())


@pytest.mark.parametrize("override", [None, "/image/custom-base"])
def test_relative_storage_base_conformance(loop, override):
    from dataclasses import replace

    from maf_sandbox.conformance import assert_storage_base_conformance

    backend = AcasSandboxBackend(_config())
    scope = f"e2e-storage-base-{uuid.uuid4()}"
    spec = replace(_spec(), work_dir=override)

    async def scenario():
        sandbox = await backend.acquire(_key(scope), spec)
        await assert_storage_base_conformance(sandbox, backend.declarations.capabilities)

    try:
        loop.run_until_complete(scenario())
    finally:
        try:
            loop.run_until_complete(_drains_to_empty(backend, scope))
        finally:
            loop.run_until_complete(backend.aclose())


class TestTheCallScopeAgainstTheService:
    """`maf_sandbox.conformance`'s CALL_SCOPE suite — the half a declaration cannot prove.

    This backend mints no name of its own, so the whole of its call-scope identity is the
    registry entry a sandbox is filed under and the service label it is created with. Two
    billable microVMs, because the property is that a second call is served a *different* one.
    """

    def test_it_answers_the_call_scope_probes(self, loop):
        backend = AcasSandboxBackend(_config())
        scope = f"e2e-{uuid.uuid4()}"
        spec = _spec()
        first = replace(_key(scope), call_id="call-a")
        second = replace(_key(scope), call_id="call-b")

        def subject_over(sandbox) -> PosixGuestSubject:
            return PosixGuestSubject(
                sandbox=sandbox,
                working_directory=_WORK,
                capabilities=backend.declarations.capabilities,
                exec_timeout=_EXEC_TIMEOUT,
            )

        async def scenario() -> None:
            sandbox = await backend.acquire(first, spec)

            async def acquire_another() -> PosixGuestSubject:
                return subject_over(await backend.acquire(second, spec))

            async def dispose_this_call() -> None:
                failure = await backend.dispose(first, kind=spec.kind)
                if failure is not None:
                    raise AssertionError(f"the call's own sandbox was not deleted: {failure}")

            async def dispose_the_other() -> None:
                await backend.dispose(second, kind=spec.kind)

            results = await assert_call_scope_conformance(
                subject_over(sandbox), acquire_another, dispose_this_call, dispose_the_other
            )
            # This backend declares every capability the suite reads with, so nothing may skip.
            assert not [r for r in results if r.skipped]

        try:
            loop.run_until_complete(scenario())
        finally:
            loop.run_until_complete(backend.dispose_scope(scope, "thread-1"))
            loop.run_until_complete(backend.aclose())


@pytest.mark.skipif(
    not _QUALIFY,
    reason="opt in to the additional ACAS identity and permissions matrix",
)
@pytest.mark.parametrize("principal", ["root", "nonroot"])
def test_file_authority(loop, principal):
    """Compare service writes, guest permissions and acquisition for the same image."""
    image = _IMAGE if principal == "root" else _NONROOT_IMAGE
    assert image, f"qualification requires the {principal} image"
    backend = AcasSandboxBackend(_config())
    key = _key(f"e2e-permissions-{uuid.uuid4().hex}")
    spec = SandboxSpec(
        kind="permissions",
        image=image,
        # The guest path is private to this disposable sandbox.
        work_dir=f"/tmp/guest-work-{uuid.uuid4().hex}",  # nosec B108
        requires=frozenset({Capability.EXEC, Capability.FILES_IN}),
        egress=Egress.CLOSED,
    )

    async def scenario():
        from maf_sandbox_acas._images import qualify_image_reference, resolve_disk_image_id

        async with backend._client_pool.lease(default_binding()) as group:
            reference = qualify_image_reference(_config().registry, image)
            disk_id = await resolve_disk_image_id(group, None, reference)
            await _service_permissions(backend, group, key, spec, disk_id, principal)
            await _adapter_permissions(backend, key, spec, principal)

    async def verify_cleanup():
        await _drains_to_empty(backend, key.scope)
        async with backend._client_pool.lease(default_binding()) as group:
            assert await backend._list_thread_sandbox_ids(group, key.scope, key.thread_id) == []

    try:
        loop.run_until_complete(asyncio.wait_for(scenario(), 420))
    finally:
        try:
            loop.run_until_complete(verify_cleanup())
        finally:
            loop.run_until_complete(backend.aclose())


_IDENTITY = "id -u && id -g && id -G"
_ARTIFACT = b"input-output"


async def _service_permissions(backend, group, key, spec, disk_id, principal):
    from azure.containerapps.sandbox import models
    from azure.core.exceptions import HttpResponseError

    from maf_sandbox_acas._backend import _sandbox_labels

    labels = _sandbox_labels(key, spec)
    policy = backend._egress_policy(spec)
    poller = await group.begin_create_sandbox(disk_id=disk_id, labels=labels, egress_policy=policy)
    client = await poller.result()
    await backend._configure(client)
    effective = await client.get_egress_policy()
    http = effective.http or effective
    assert http.default_action == "Deny" and not http.host_rules and not http.rules
    identity = await client.exec(_IDENTITY)
    assert identity.exit_code == 0
    uid, gid, groups = identity.stdout.splitlines()
    print(principal, "default", uid, gid, groups)
    assert (uid == "0") == (principal == "root")

    # The high-level helpers omit user, createParents and securityContext.
    operations = group._generated.sandboxes
    for user in ("10001", "10002", "nobody"):
        try:
            explicit = await operations.execute_shell_command(
                client.sandbox_id,
                models.ExecuteSandboxShellCommandContent(command=_IDENTITY, user=user),
                retry_total=0,
            )
        except HttpResponseError as error:
            if error.status_code == 500 and "failed to resolve user" in str(error):
                print(principal, "command user", user, "unresolved", error.status_code)
            else:
                _setting_rejected(f"command user {user}", error)
        else:
            print(principal, "command user", user, explicit.exit_code, explicit.stdout.splitlines())

    work = spec.work_dir
    protected = "/protected-probe"
    await client.write_file(f"{protected}/input", b"input", create_dirs=True)
    assert (await client.exec(f"mkdir {work}")).exit_code == 0
    await client.write_file(f"{work}/native/input", b"input", create_dirs=True)
    try:
        await operations.create_directory(
            client.sandbox_id,
            models.MkDirContent(path=f"{work}/parents/mode", create_parents=True, mode=0o751),
        )
    except HttpResponseError as error:
        _setting_rejected("mkdir", error)
    else:
        await client.write_file(f"{work}/parents/mode/input", b"input", create_dirs=False)
        await _exercise_directory(client, f"{work}/parents/mode", "mode")
        await _metadata(client, f"{work}/parents")
    assert (
        await client.exec(f"mkdir {work}/guest && printf input > {work}/guest/input")
    ).exit_code == 0
    await _metadata(client, work)
    await _exercise_directory(client, f"{work}/native", "native")
    for directory, label, writable in (
        (protected, "protected", principal == "root"),
        (f"{work}/guest", "guest", True),
    ):
        result = await _exercise_directory(client, directory, label)
        assert result == [writable] * 3

    for phase in ("cold", "warm"):
        if phase == "warm":
            client = group.get_sandbox_client(client.sandbox_id)
            await client.ensure_running(timeout=60)
        result = await client.exec(
            f"printf input > {phase}.in && (cat {phase}.in && printf '%s' -output) > {phase}.out",
            working_directory=work,
        )
        assert result.exit_code == 0
        path = f"{work}/{phase}.out"
        info = await client.stat_file(path)
        assert (
            info.size == len(_ARTIFACT)
            and info.is_symbolic_link is False
            and info.is_directory is False
        )
        data = bytearray()
        async for chunk in await operations.read_file(client.sandbox_id, path=path):
            assert len(data) + len(chunk) <= len(_ARTIFACT)
            data.extend(chunk)
        assert data == _ARTIFACT
        await _metadata(client, path)
    await (await client.begin_delete()).result()

    if principal == "root":
        for level in ("container", "pod"):
            await _explicit_identity(group, disk_id, labels, policy, level)


def _setting_rejected(setting, error):
    if error.status_code not in (400, 422):
        raise error
    print(setting, "rejected", error.status_code, getattr(error.error, "code", None))


async def _explicit_identity(group, disk_id, labels, policy, level):
    from azure.containerapps.sandbox import models
    from azure.core.exceptions import HttpResponseError

    context = {"runAsUser": 10001, "runAsGroup": 10002, "runAsNonRoot": True}
    container: dict[str, Any] = {
        "name": "main",
        "diskImage": {"id": disk_id},
        "resources": {"cpu": "1000m", "memory": "2048Mi"},
    }
    pod: dict[str, Any] = {"containers": [container]}
    if level == "container":
        container["securityContext"] = context
    else:
        pod["securityContext"] = {**context, "supplementalGroups": [10003]}
    body = models.CreateSandboxContent(
        {
            "labels": labels,
            "sourcesRef": {"pod": pod},
            "resources": {"cpu": "1000m", "memory": "2048Mi"},
            "egressPolicy": policy,
            "lifecycle": {
                "autoSuspendPolicy": {"enabled": True, "interval": 300, "mode": "Memory"}
            },
        }
    )
    try:
        created = await group._generated.sandboxes.create(body, retry_total=0)
    except HttpResponseError as error:
        _setting_rejected(level, error)
        return
    client = group.get_sandbox_client(created.id)
    try:
        async with asyncio.timeout(90):
            while (state := (await client.get()).state) != "Running":
                assert state not in ("Failed", "Deleting", "Stopped"), state
                await asyncio.sleep(2)
        identity = await client.exec(_IDENTITY)
        assert identity.exit_code == 0
        print(level, "requested 10001:10002", identity.stdout.splitlines())
    finally:
        await (await client.begin_delete()).result()


async def _metadata(client, path):
    result = await client.exec(f"stat -c '%u:%g %a' {shlex.quote(path)}")
    assert result.exit_code == 0
    print(path, result.stdout.strip())


async def _exercise_directory(client, directory, label):
    await _metadata(client, directory)
    await _metadata(client, f"{directory}/input")
    results = []
    for command in ("printf x > new", "printf y >> input", "rm input"):
        result = await client.exec(command, working_directory=directory)
        results.append(result.exit_code == 0)
    print(label, "create modify remove", results)
    return results


async def _adapter_permissions(backend, key, spec, principal):
    outputs = replace(spec, requires=spec.requires | {Capability.FILES_OUT})
    work = spec.work_dir
    first = None
    for phase in ("cold", "warm"):
        try:
            sandbox = await backend.acquire(key, outputs)
        except SandboxCapabilityNotSupported as error:
            assert principal == "nonroot" and "files_out" in str(error)
            print(principal, phase, "FILES_OUT refused")
            sandbox = await backend.acquire(key, spec)
            granted = False
        else:
            granted = True
        if phase == "cold":
            first = sandbox.instance_id
        else:
            assert sandbox.instance_id == first
        removal = await sandbox.probe_guest_removal()
        assert removal is not None
        print(principal, phase, "removal", removal, "FILES_OUT", granted)
        identity = await sandbox.exec(_IDENTITY, working_directory=work, timeout=30)
        assert identity.exit_code == 0
        assert (identity.stdout.splitlines()[0] == "0") == (principal == "root")
        await sandbox.write_file(f"{phase}.in", b"input", working_directory=work)
        result = await sandbox.exec(
            f"(cat {phase}.in && printf -- -output) > {phase}.out && cat {phase}.out",
            working_directory=work,
            timeout=30,
        )
        assert result.exit_code == 0 and result.stdout_bytes == _ARTIFACT
        if granted:
            assert (
                await sandbox.read_file(
                    f"{phase}.out", working_directory=work, max_bytes=len(_ARTIFACT)
                )
                == _ARTIFACT
            )
