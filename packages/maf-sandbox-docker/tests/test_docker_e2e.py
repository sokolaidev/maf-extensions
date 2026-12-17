"""Live tests against a real ``docker`` engine and a real container image.

Skipped unless the ``docker`` client is on ``PATH`` and ``MAF_SANDBOX_DOCKER_E2E_IMAGE`` names
an image to run. Both are set by the ``docker-e2e`` job in ``tests.yml``, so this runs on
**every pull request** — the one live backend suite that can, since wslc needs Windows and acas
needs a billable Azure sandbox. Locally it runs where a developer sets the variables by hand.

It is the acceptance gate for the ``FILES_OUT`` protocol: the offline suite pins every command
line, and what is left to prove is that a real engine does what this backend believes — that a
declared output written by a workload stats and comes back byte-identical, that an over-cap
output is refused before its content moves, that a symlinked output is refused on the tar
entry's type bit, and that the shared probes in :mod:`maf_sandbox.conformance` come back clean
against a real daemon rather than against a fake that agrees with this package.

Deliberately lightweight: a tiny image, no model, seconds not minutes. The image is read from
the environment rather than written down here so a local tag never becomes a committed one; any
Linux image with ``sh``, ``sleep`` and a way to write a file will do.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import http.server
import ipaddress
import json
import os
import posixpath
import shlex
import shutil
import socket
import subprocess
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from maf_sandbox import (
    Capability,
    Egress,
    EgressRule,
    EntryKind,
    HostToolRegistry,
    HostToolRun,
    Isolation,
    OsFamily,
    ProgramRequirements,
    SandboxCapabilityNotSupported,
    SandboxKey,
    SandboxProgramTimeout,
    SandboxRouter,
    SandboxSpec,
    SandboxTransferCapExceeded,
    TransferLimits,
    collect_outputs,
    guest_run_layout,
    host_tool_calls_over_exec,
    launcher_script,
)
from maf_sandbox.conformance import (
    PosixGuestSubject,
    assert_call_scope_conformance,
    assert_egress_conformance,
    assert_exec_conformance,
    assert_files_delete_conformance,
    assert_files_in_conformance,
    assert_files_out_conformance,
)

# Feature-detected, not floored: the published-cores gate runs this suite against every
# core the range admits, and cores before 0.23 have no Sandbox.reclaim to conform to.
try:
    from maf_sandbox.conformance import assert_reclaim_conformance
except ImportError:
    assert_reclaim_conformance = None

# The same, for the reach rule's suite, which arrives with the core that states the rule.
try:
    from maf_sandbox.conformance import assert_reach_conformance
except ImportError:
    assert_reach_conformance = None

from maf_sandbox_docker import DockerReapResult, DockerSandboxBackend, DockerSandboxConfig
from maf_sandbox_docker._backend import _container_name, _Freezes, _sandbox_labels

_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_IMAGE")
_PROXY_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_PROXY_IMAGE")
#: An image whose `USER` is not root and whose `work_dir` the build already carries, the shape
#: `images/bicep-sandbox/Dockerfile` has. Every other image this suite runs is root's (#680).
_NONROOT_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_NONROOT_IMAGE")
#: The same, but with `work_dir` owned by that user rather than root — the one ownership shape
#: root cannot empty once the container's capabilities are dropped.
_GUEST_OWNED_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_GUEST_OWNED_IMAGE")
#: The same again, but with the directory *above* `work_dir` given to that user — which is
#: another ancestry shape for guest-authority reclamation.
_LOOSE_PARENT_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_LOOSE_PARENT_IMAGE")
#: An image whose `USER` is a *name* rather than a numeric pair, so uid and gid come from the
#: container's own `/etc/passwd`. Its gid is not its uid, which is what lets a gid that was read
#: be told apart from one guessed to equal the uid.
_NAMED_USER_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_NAMED_USER_IMAGE")
#: The same named user, but carrying `/maf-sandbox` with no `work_dir` under it: the one shape
#: where `write_file` has to send `work_dir` itself as an entry rather than let docker make it.
_ABSENT_WORK_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_ABSENT_WORK_IMAGE")
_COMMAND_PROBE_IMAGE = os.environ.get("MAF_SANDBOX_DOCKER_E2E_COMMAND_PROBE_IMAGE")
#: What the images above put in `work_dir` at build time: the control for a reclaim.
_CARRIED = "carried.json"

pytestmark = pytest.mark.skipif(
    shutil.which("docker") is None or not _IMAGE,
    reason="needs the docker client on PATH and MAF_SANDBOX_DOCKER_E2E_IMAGE naming a runnable image",
)

_WORK = "/maf-sandbox/work"


@pytest.mark.parametrize("image", [_IMAGE, _ABSENT_WORK_IMAGE], ids=["root", "nonroot"])
def test_acquire_prepares_base_before_exec_and_repairs_warm_reuse(image):
    if not image:
        pytest.skip("needs the corresponding Docker E2E image")

    async def scenario():
        backend = DockerSandboxBackend(DockerSandboxConfig())
        key = _key("acquire-work-dir-" + uuid.uuid4().hex[:10])
        spec = SandboxSpec(
            kind="base",
            image=image,
            work_dir="/maf-sandbox/acquire-test",
            requires=frozenset({Capability.EXEC}),
        )
        try:
            sandbox = await backend.acquire(key, spec)
            first_id = sandbox.instance_id
            for state in ("cold", "warm", "repaired", "restarted"):
                if state == "repaired":
                    emptied = await sandbox.exec(
                        ["rm", "-f", "marker"], working_directory=spec.work_dir, timeout=30
                    )
                    assert emptied.exit_code == 0, emptied.stderr
                    removed = await backend._docker(
                        "exec",
                        "--user",
                        "0",
                        sandbox.container_name,
                        "rmdir",
                        "--",
                        spec.work_dir,
                        timeout=30,
                    )
                    assert removed.returncode == 0
                if state == "restarted":
                    stopped = await backend._docker("stop", sandbox.container_name, timeout=30)
                    assert stopped.returncode == 0
                if state != "cold":
                    sandbox = await backend.acquire(key, spec)
                assert sandbox.instance_id == first_id
                result = await sandbox.exec(
                    "printf ok > marker; cat marker",
                    working_directory=spec.work_dir,
                    timeout=30,
                )
                assert result.exit_code == 0, (state, result)
                assert result.stdout == "ok"
        finally:
            assert await backend.dispose(key, kind=spec.kind) is None

    asyncio.run(scenario())


@pytest.mark.skipif(not _COMMAND_PROBE_IMAGE, reason="needs the missing-commands fixture image")
class TestCommandProbes:
    @pytest.mark.parametrize(
        "capability", [Capability.EXEC, Capability.FILES_DELETE, Capability.HOST_TOOLS]
    )
    def test_missing_commands_are_refused_at_acquire(self, capability):
        backend = DockerSandboxBackend(DockerSandboxConfig())
        router = SandboxRouter([backend], min_isolation=Isolation.CONTAINER)
        key = _key(f"e2e-command-{uuid.uuid4()}")
        spec = SandboxSpec(
            kind="commands",
            image=_COMMAND_PROBE_IMAGE,
            requires=frozenset({capability}),
            program=ProgramRequirements() if capability == Capability.HOST_TOOLS else None,
        )

        async def scenario():
            router.ensure_can_serve(spec)
            try:
                with pytest.raises(
                    SandboxCapabilityNotSupported, match=rf"{capability}.*command probe exited"
                ):
                    await router.acquire(key, spec)
            finally:
                await router.dispose(key)

        asyncio.run(scenario())
        assert not _names_on_the_machine(_container_name(key, spec.kind))

    def test_file_transfers_work_and_a_stronger_warm_request_is_refused(self):
        backend = DockerSandboxBackend(DockerSandboxConfig())
        key = _key(f"e2e-command-{uuid.uuid4()}")
        spec = SandboxSpec(
            kind="commands",
            image=_COMMAND_PROBE_IMAGE,
            requires=frozenset({Capability.FILES_IN, Capability.FILES_OUT}),
        )

        async def scenario():
            try:
                sandbox = await backend.acquire(key, spec)
                await sandbox.write_file("marker", b"bytes", working_directory=spec.work_dir)
                assert (
                    await sandbox.read_file("marker", working_directory=spec.work_dir, max_bytes=10)
                    == b"bytes"
                )
                stronger = SandboxSpec(
                    kind=spec.kind, image=spec.image, requires=frozenset({Capability.EXEC})
                )
                with pytest.raises(SandboxCapabilityNotSupported, match="sh"):
                    await backend.acquire(key, stronger)
                reused = await backend.acquire(key, spec)
                assert reused.instance_id == sandbox.instance_id
            finally:
                await backend.dispose(key)

        asyncio.run(scenario())
        assert not _names_on_the_machine(_container_name(key, spec.kind))


def _spec(**kw) -> SandboxSpec:
    return SandboxSpec(kind="e2e", image=_IMAGE, work_dir=_WORK, **kw)


def _key(scope: str) -> SandboxKey:
    return SandboxKey(scope=scope, thread_id="thread-1", agent_id="devops-engineer")


def _names_on_the_machine(name: str) -> list[str]:
    """Every container currently named ``name``, read with docker rather than the backend."""
    out = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line == name]


@pytest.mark.skipif(
    not _NONROOT_IMAGE,
    reason="needs MAF_SANDBOX_DOCKER_E2E_NONROOT_IMAGE naming an image whose USER is not root",
)
class TestAGuestThatIsNotRoot:
    """The file plane against an image whose ``USER`` is not root."""

    def _spec(self, image: str | None = None) -> SandboxSpec:
        return SandboxSpec(kind="e2e-nonroot", image=image or _NONROOT_IMAGE, work_dir=_WORK)

    def _as_root(self, container: str, script: str) -> str:
        """One command in the container with root's authority, from outside the backend."""
        done = subprocess.run(
            ["docker", "exec", "--user", "0", container, "sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def test_reclaim_reports_permission_failure_under_a_root_owned_work_dir(self):
        """Without DAC_OVERRIDE neither principal can remove this whole tree."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "left behind\n", working_directory=_WORK
            )

            with pytest.raises(OSError, match="Permission denied"):
                await sandbox.reclaim(call_directory, working_directory=_WORK, timeout=60)
            assert await sandbox.stat_file(call_directory, working_directory=_WORK) is not None
            assert await sandbox.stat_file(_CARRIED, working_directory=_WORK) is not None

        try:
            asyncio.run(scenario())
        finally:
            assert not asyncio.run(backend.dispose_scope(scope, "thread-1")).undisposed
        assert not _names_on_the_machine(_container_name(_key(scope), self._spec().kind))

    @pytest.mark.skipif(not _GUEST_OWNED_IMAGE, reason="needs the guest-owned work-dir image")
    def test_reclaim_removes_shared_inputs_and_guest_outputs(self):
        """A guest-owned work directory permits reclamation without capability grants."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec(_GUEST_OWNED_IMAGE))
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/program.py", "print(1)\n", working_directory=_WORK
            )
            wrote = await sandbox.exec(
                [
                    "sh",
                    "-c",
                    f"mkdir -p {call_directory}/work && echo mine > {call_directory}/work/output.txt",
                ],
                working_directory="/",
                timeout=60,
            )
            assert wrote.exit_code == 0, wrote.stderr

            await sandbox.reclaim(call_directory, working_directory=_WORK, timeout=60)

            left = await sandbox.exec(["ls", "-A", _WORK], working_directory="/", timeout=60)
            assert left.exit_code == 0, left.stderr
            assert left.stdout.split() == [_CARRIED]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_remove_reports_permission_failure_under_a_root_owned_work_dir(self):
        """Deleting a host-written file still requires write access to its parent."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            await sandbox.write_file(f"{_WORK}/doomed.txt", "x", working_directory=_WORK)

            with pytest.raises(OSError, match="Permission denied"):
                await sandbox.remove("doomed.txt", working_directory=_WORK)
            assert (
                await sandbox.read_file("doomed.txt", working_directory=_WORK, max_bytes=1) == b"x"
            )
            assert await sandbox.stat_file(_CARRIED, working_directory=_WORK) is not None

        try:
            asyncio.run(scenario())
        finally:
            assert not asyncio.run(backend.dispose_scope(scope, "thread-1")).undisposed
        assert not _names_on_the_machine(_container_name(_key(scope), self._spec().kind))

    @pytest.mark.skipif(not _GUEST_OWNED_IMAGE, reason="needs the guest-owned work-dir image")
    def test_remove_deletes_a_host_written_file_under_a_guest_owned_work_dir(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec(_GUEST_OWNED_IMAGE))
            await sandbox.write_file(f"{_WORK}/doomed.txt", "x", working_directory=_WORK)

            await sandbox.remove("doomed.txt", working_directory=_WORK)

            assert await sandbox.stat_file("doomed.txt", working_directory=_WORK) is None
            assert await sandbox.stat_file(_CARRIED, working_directory=_WORK) is not None

        try:
            asyncio.run(scenario())
        finally:
            assert not asyncio.run(backend.dispose_scope(scope, "thread-1")).undisposed
        assert not _names_on_the_machine(_container_name(_key(scope), self._spec().kind))

    def test_a_guest_command_still_runs_as_the_image_user(self):
        """The half that must not move: `exec` is the guest program's."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            whoami = await sandbox.exec(["id", "-u"], working_directory="/", timeout=60)
            assert whoami.exit_code == 0, whoami.stderr
            assert whoami.stdout.strip() not in ("", "0")

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_a_nonroot_guest_can_rewrite_and_delete_what_the_host_wrote(self):
        """What `write_file` lands on a non-root image is the image user's, so the guest
        program can append to it, write beside it, and take it away — the file plane a
        root guest has always had.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec(_NONROOT_IMAGE))
            shared = f"{_WORK}/inputs/shared.csv"
            await sandbox.write_file(shared, "a,b\n1,2\n", working_directory=_WORK)

            appended = await sandbox.exec(
                ["sh", "-c", f"echo 3,4 >> {shared}"], working_directory="/", timeout=60
            )
            assert appended.exit_code == 0, appended.stderr

            read_back = await sandbox.read_file(shared, working_directory=_WORK, max_bytes=4096)
            assert read_back == b"a,b\n1,2\n3,4\n"

            # The directory `write_file` made is the guest's too, so the program can
            # create beside what the host put there.
            created = await sandbox.exec(
                ["sh", "-c", f"echo mine > {_WORK}/inputs/mine.txt"],
                working_directory="/",
                timeout=60,
            )
            assert created.exit_code == 0, created.stderr
            mine = await sandbox.read_file(
                f"{_WORK}/inputs/mine.txt", working_directory=_WORK, max_bytes=4096
            )
            assert mine == b"mine\n"

            # The delete half, on the file the host wrote: a non-root guest has to be able
            # to remove what the host shared in.
            removed = await sandbox.exec(
                ["sh", "-c", f"rm {shared}"], working_directory="/", timeout=60
            )
            assert removed.exit_code == 0, removed.stderr
            assert await sandbox.stat_file("inputs/shared.csv", working_directory=_WORK) is None

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_a_nonroot_guest_owns_what_write_file_created(self):
        """The ownership itself, read back from the container: the file and the call
        directory under it carry the image user's uid and its primary gid, so `reclaim` as
        that user can take the tree away.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec(_NONROOT_IMAGE))
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "left behind\n", working_directory=_WORK
            )

            identity = await sandbox.exec(
                ["sh", "-c", "echo $(id -u):$(id -g)"], working_directory="/", timeout=60
            )
            assert identity.exit_code == 0, identity.stderr
            owner = await sandbox.exec(
                ["sh", "-c", f"stat -c '%u:%g' {call_directory} {call_directory}/note"],
                working_directory="/",
                timeout=60,
            )
            assert owner.exit_code == 0, owner.stderr
            assert owner.stdout.split() == [identity.stdout.strip()] * 2

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


@pytest.mark.skipif(
    not _NAMED_USER_IMAGE,
    reason="needs MAF_SANDBOX_DOCKER_E2E_NAMED_USER_IMAGE naming an image whose USER is a name",
)
class TestAGuestNamedRatherThanNumbered:
    """A named `USER` against a real engine, over a `work_dir` the image already carries.

    A numeric pair is taken from `Config.User` as-is, so only an image naming a *user* reaches
    the account files at all.  This one pairs that with a `work_dir` built into the image,
    which leaves the call directory's parent root's — the half of the pair that decides which
    removals the guest can make.  `TestAnImageThatDoesNotCarryItsWorkDir` is the other half.
    """

    def _spec(self) -> SandboxSpec:
        return SandboxSpec(kind="e2e-named", image=_NAMED_USER_IMAGE, work_dir=_WORK)

    def test_a_named_user_resolves_to_the_uid_and_gid_its_passwd_entry_names(self):
        """`app` is `10001:20001` in the image's `/etc/passwd`, read host-side over the pull
        surface.  The gid is the half that matters: it is not the uid, so a run that reported
        `10001:10001` would be guessing, and one reporting `0:0` would be the pre-fix fallback.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "written by the host\n", working_directory=_WORK
            )
            # Read with the guest's own `stat`, so the assertion is about what landed on the
            # filesystem rather than about what the backend believes it sent.
            owners = await sandbox.exec(
                ["sh", "-c", f"stat -c '%u:%g' {call_directory} {call_directory}/note"],
                working_directory="/",
                timeout=60,
            )
            assert owners.exit_code == 0, owners.stderr
            assert owners.stdout.split() == ["10001:20001", "10001:20001"]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_the_guest_can_delete_what_the_host_wrote_beside_it(self):
        """Guest-owned contents are removable even when the root-owned parent prevents unlinking the call directory."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "left behind\n", working_directory=_WORK
            )

            removed = await sandbox.exec(
                ["sh", "-c", f"rm {call_directory}/note"], working_directory="/", timeout=60
            )
            assert removed.exit_code == 0, removed.stderr

            listed = await sandbox.exec(
                ["sh", "-c", f"ls -A {call_directory}"], working_directory="/", timeout=60
            )
            assert listed.exit_code == 0, listed.stderr
            assert listed.stdout.split() == []

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


@pytest.mark.skipif(
    not _ABSENT_WORK_IMAGE,
    reason="needs MAF_SANDBOX_DOCKER_E2E_ABSENT_WORK_IMAGE naming an image carrying no work_dir",
)
class TestAnImageThatDoesNotCarryItsWorkDir:
    """`work_dir` absent at build time, against a real engine.

    Docker creates an intermediate the entries do not name as root whatever the file entry
    says, so this is the shape where `work_dir` itself has to travel as an explicit entry.
    Every other live image builds `work_dir` in, so the branch runs only here.
    """

    def _spec(self) -> SandboxSpec:
        return SandboxSpec(kind="e2e-absent", image=_ABSENT_WORK_IMAGE, work_dir=_WORK)

    def test_the_work_dir_itself_arrives_owned_by_the_image_user(self):
        """`/maf-sandbox` exists and is root's; `work_dir` does not exist at all. It has to
        arrive as the guest's, or the call directory under it is root's and cannot be emptied.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "written by the host\n", working_directory=_WORK
            )
            owners = await sandbox.exec(
                ["sh", "-c", f"stat -c '%u:%g' {_WORK} {call_directory}"],
                working_directory="/",
                timeout=60,
            )
            assert owners.exit_code == 0, owners.stderr
            assert owners.stdout.split() == ["10001:20001", "10001:20001"]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_the_guest_removes_the_call_directory_the_write_created(self):
        """A newly created work directory and its contents are removable by their guest owner."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "left behind\n", working_directory=_WORK
            )

            removed = await sandbox.exec(
                ["sh", "-c", f"rm -rf {call_directory}"], working_directory="/", timeout=60
            )
            assert removed.exit_code == 0, removed.stderr

            listed = await sandbox.exec(
                ["sh", "-c", f"ls -A {_WORK}"], working_directory="/", timeout=60
            )
            assert listed.exit_code == 0, listed.stderr
            assert listed.stdout.split() == []

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


@pytest.mark.skipif(
    not _GUEST_OWNED_IMAGE,
    reason="needs MAF_SANDBOX_DOCKER_E2E_GUEST_OWNED_IMAGE naming a non-root image owning work_dir",
)
class TestAWorkDirTheImageGaveItsOwnUser:
    """``work_dir`` owned by the image's own user."""

    def _spec(self) -> SandboxSpec:
        return SandboxSpec(kind="e2e-nocaps", image=_GUEST_OWNED_IMAGE, work_dir=_WORK)

    def test_it_answers_the_reach_probes(self):
        """`maf_sandbox.conformance`'s REACH suite, on the one image whose write probe bites.

        A guest that is neither root nor locked out of `work_dir`: the other two images stop the
        write probe, one for having no second authority and one for leaving the guest nothing to
        swap. The removal probe stops here too, because its protected directory has to be one
        the file plane created and the guest cannot reopen, and this plane hands the guest
        everything it makes under `work_dir`. What either probe's pass is worth is in
        `maf_sandbox.conformance`.
        """
        if assert_reach_conformance is None:
            pytest.skip("this maf-sandbox predates the reach suite (< 0.35)")
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            # The narrowing does not cross into this closure; the assert re-establishes it.
            assert assert_reach_conformance is not None
            results = await assert_reach_conformance(
                PosixGuestSubject(
                    sandbox=sandbox,
                    working_directory=_WORK,
                    capabilities=backend.declarations.capabilities,
                )
            )
            # `skipped` reports the capability gate and nothing else — a probe that stopped on
            # its own calibration passes and is counted here as a pass — so the two checks below
            # are what establish that the *write* probe reached its assertion on this image. The
            # removal probe stops whatever they say, for the reason the docstring gives.
            assert not [r for r in results if r.skipped]
            identity = await sandbox.exec(["id", "-u"], working_directory="/", timeout=60)
            assert identity.stdout.strip() != "0"
            owner = await sandbox.exec(
                ["sh", "-c", f"test -w {_WORK} && echo writable"],
                working_directory="/",
                timeout=60,
            )
            assert owner.stdout.strip() == "writable"

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_reclaim_runs_as_the_image_user(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig(cap_drop_all=True))

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "left behind\n", working_directory=_WORK
            )

            await sandbox.reclaim(call_directory, working_directory=_WORK, timeout=60)

            left = await sandbox.exec(["ls", "-A", _WORK], working_directory="/", timeout=60)
            assert left.exit_code == 0, left.stderr
            assert left.stdout.split() == [_CARRIED]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_remove_runs_at_the_guest_authority_and_still_deletes(self):
        """The guest can remove the file uploaded with its own ownership."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig(cap_drop_all=True))

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            await sandbox.write_file(f"{_WORK}/doomed.txt", "x", working_directory=_WORK)

            await sandbox.remove("doomed.txt", working_directory=_WORK)

            assert await sandbox.stat_file("doomed.txt", working_directory=_WORK) is None

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_remove_of_a_host_written_subdirectory_runs_at_the_guest_and_succeeds(self):
        """The walk finds a component of the path the guest could have swapped, so the
        removal stays at the guest's authority — and it succeeds, because the parent it
        empties is one `write_file` made guest-owned.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            await sandbox.write_file(f"{_WORK}/sub/doomed.txt", "x", working_directory=_WORK)

            await sandbox.remove("sub/doomed.txt", working_directory=_WORK)

            assert await sandbox.stat_file("sub/doomed.txt", working_directory=_WORK) is None

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


@pytest.mark.skipif(
    not _LOOSE_PARENT_IMAGE,
    reason="needs MAF_SANDBOX_DOCKER_E2E_LOOSE_PARENT_IMAGE naming an image whose guest owns a "
    "directory above work_dir",
)
class TestAnImageThatGivesAwayADirectoryAboveWorkDir:
    """An image that lets the guest swap `work_dir` itself, which is what the acquire-time
    check is for.
    """

    def _spec(self) -> SandboxSpec:
        return SandboxSpec(kind="e2e-loose", image=_LOOSE_PARENT_IMAGE, work_dir=_WORK)

    def test_reclaim_at_guest_authority_succeeds(self):
        """Reclamation removes guest-owned files without raising the command authority."""
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            call_directory = f"{_WORK}/abc123def456"
            await sandbox.write_file(
                f"{call_directory}/note", "left behind\n", working_directory=_WORK
            )

            await sandbox.reclaim(call_directory, working_directory=_WORK, timeout=60)

            left = await sandbox.exec(["ls", "-A", _WORK], working_directory="/", timeout=60)
            assert left.exit_code == 0, left.stderr
            assert left.stdout.split() == [_CARRIED]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_a_swapped_work_dir_takes_the_removal_nowhere_it_could_not_reach(self):
        """The attack the check exists for, run for real: the guest swaps `work_dir` for a link
        to a directory it does not own, and the redirected `rm` reaches nothing new.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), self._spec())
            plant_the_target = (
                "mkdir -p /victim/abc123def456"
                " && echo treasure > /victim/abc123def456/t"
                " && chmod 755 /victim"
            )
            planted = subprocess.run(
                [
                    "docker",
                    "exec",
                    "--user",
                    "0",
                    sandbox.container_name,
                    "sh",
                    "-c",
                    plant_the_target,
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert planted.returncode == 0, planted.stderr

            swapped = await sandbox.exec(
                ["sh", "-c", f"mv {_WORK} {_WORK}.orig && ln -s /victim {_WORK}"],
                working_directory="/",
                timeout=60,
            )
            assert swapped.exit_code == 0, swapped.stderr

            with contextlib.suppress(OSError):
                await sandbox.reclaim(f"{_WORK}/abc123def456", working_directory=_WORK, timeout=60)

            survived = subprocess.run(
                [
                    "docker",
                    "exec",
                    "--user",
                    "0",
                    sandbox.container_name,
                    "test",
                    "-f",
                    "/victim/abc123def456/t",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert survived.returncode == 0, "a root removal followed the swapped parent"

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestALiveContainer:
    def test_write_exec_reuse_and_dispose_round_trip(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            await sandbox.write_file(
                "/maf-sandbox/work/nested/deep/main.txt",
                "param naïve string\n",
                working_directory=_WORK,
            )

            read_back = await sandbox.exec(
                ["cat", "nested/deep/main.txt"], working_directory=_WORK, timeout=60
            )
            assert read_back.exit_code == 0, read_back.stderr
            assert read_back.stdout == "param naïve string\n"

            failing = await sandbox.exec("exit 7", working_directory=_WORK, timeout=60)
            assert failing.exit_code == 7

            warm = await backend.acquire(_key(scope), _spec())
            assert warm.container_name == sandbox.container_name

            await backend.dispose(_key(scope))
            assert _names_on_the_machine(sandbox.container_name) == []

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_dispose_scope_finds_the_container_by_its_labels(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> str:
            sandbox = await backend.acquire(_key(scope), _spec())
            # Purged through a second backend: the labels on the container, not this process's
            # memory, are what a conversation delete has to find.
            purged = await DockerSandboxBackend(DockerSandboxConfig()).dispose_scope(
                scope, "thread-1"
            )
            assert purged.disposed >= 1
            assert purged.undisposed is None
            return sandbox.container_name

        try:
            name = asyncio.run(scenario())
            assert _names_on_the_machine(name) == []
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestReapAgainstARealEngine:
    @pytest.mark.parametrize("workload_present", [True, False])
    @pytest.mark.parametrize("replace_before_remove", [True, False], ids=["replace", "remove"])
    def test_a_fresh_backend_reaps_by_age_and_scope_with_its_infrastructure(
        self, workload_present, replace_before_remove
    ):
        scope = f"reap-e2e-{uuid.uuid4().hex}"
        key, spec = _key(scope), _spec()
        name = _container_name(key, spec.kind)
        labels = [
            arg for k, v in _sandbox_labels(key, spec).items() for arg in ("--label", f"{k}={v}")
        ]
        containers: list[str] = []
        network = ""

        def docker(*args: str) -> str:
            return subprocess.run(
                ["docker", *args], capture_output=True, text=True, timeout=60, check=True
            ).stdout.strip()

        def create_container(suffix: str, container_network: str) -> str:
            role = ("--label", "maf-sandbox.role=proxy") if suffix else ()
            container = docker(
                "run",
                "-d",
                "--name",
                name + suffix,
                "--network",
                container_network,
                *labels,
                *role,
                "--entrypoint",
                "sleep",
                str(_IMAGE),
                "300",
            )
            containers.append(container)
            return container

        try:
            network = docker("network", "create", "--internal", *labels, name + "-net")
            for suffix in ("", "-proxy") if workload_present else ("-proxy",):
                create_container(suffix, network)
            backend = DockerSandboxBackend(DockerSandboxConfig())
            assert asyncio.run(backend.reap(timedelta(days=1), scope=scope)) == DockerReapResult()
            assert (
                asyncio.run(backend.reap(timedelta(microseconds=1), scope=scope + "-other"))
                == DockerReapResult()
            )
            if replace_before_remove:
                native_docker = backend._docker

                async def replace_anchor(*args, **kwargs):
                    if args == ("rm", "-f", containers[0]):
                        docker("rm", "-f", containers[0])
                        create_container("" if workload_present else "-proxy", "none")
                    return await native_docker(*args, **kwargs)

                backend._docker = replace_anchor
            result = asyncio.run(backend.reap(timedelta(microseconds=1), scope=scope))
            if replace_before_remove:
                assert result == DockerReapResult(proxies_removed=int(workload_present))
                assert (
                    docker("container", "inspect", "--format", "{{.Id}}", containers[-1])
                    == containers[-1]
                )
                assert (
                    docker("network", "inspect", "--format", "{{json .Containers}}", network)
                    == "{}"
                )
                return
            assert result == DockerReapResult(int(workload_present), 1, 1)
            assert docker("ps", "-a", "--filter", f"label=maf-sandbox.scope={scope}", "-q") == ""
            assert (
                docker("network", "ls", "--filter", f"label=maf-sandbox.scope={scope}", "-q") == ""
            )
            assert (
                asyncio.run(backend.reap(timedelta(microseconds=1), scope=scope))
                == DockerReapResult()
            )
        finally:
            for id in containers:
                subprocess.run(["docker", "rm", "-f", id], capture_output=True, timeout=60)
            if network:
                subprocess.run(
                    ["docker", "network", "rm", network], capture_output=True, timeout=60
                )


class TestTheGuestFamilyAgainstARealDaemon:
    """What `create` reads off the daemon this suite is pointed at, and the workload it admits.

    The mapping is asserted rather than the environment: the daemon is read again here, with
    `docker` rather than through the backend, so the test says the same thing on a Linux runner
    and on a Windows-container daemon.
    """

    @staticmethod
    def _daemon_os() -> str:
        return (
            subprocess.run(
                ["docker", "version", "--format", "{{.Server.Os}}"],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
            .stdout.strip()
            .lower()
        )

    def test_the_declaration_is_what_the_daemon_reports(self):
        backend = asyncio.run(DockerSandboxBackend.create(DockerSandboxConfig()))
        posix = frozenset({OsFamily.POSIX})
        assert backend.declarations.os_families == (
            posix if self._daemon_os() == "linux" else frozenset()
        )

    def test_the_plain_constructor_declares_nothing_against_the_same_daemon(self):
        assert DockerSandboxBackend(DockerSandboxConfig()).declarations.os_families == frozenset()

    def test_a_workload_requiring_the_declared_family_is_served_and_runs(self):
        """The declaration backed by a container rather than matched on paper: the router
        admits the spec, and the guest the backend hands back takes POSIX argv."""
        if self._daemon_os() != "linux":
            pytest.skip("this daemon does not run the family this suite's image is built for")
        scope = f"e2e-{uuid.uuid4()}"
        backend = asyncio.run(DockerSandboxBackend.create(DockerSandboxConfig()))
        router = SandboxRouter([backend], min_isolation=Isolation.CONTAINER)
        spec = _spec(requires_os_family=OsFamily.POSIX)

        async def scenario() -> None:
            router.ensure_can_serve(spec)
            sandbox = await router.acquire(_key(scope), spec)
            # At `/` rather than `work_dir`: what this asserts is the guest's grammar and
            # argv, which every Linux image answers for, not a directory some of them carry.
            ran = await sandbox.exec(
                ["sh", "-c", "printf posix"], working_directory="/", timeout=60
            )
            assert ran.exit_code == 0, ran.stderr
            assert ran.stdout == "posix"

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestFilesOutAgainstARealEngine:
    """The acceptance gate: stat, read, cap refusal and symlink refusal on a live tar stream."""

    @pytest.mark.parametrize("path", ["out.png", "café.txt", "a" * 120 + ".txt"])
    def test_a_written_output_stats_and_reads_back_byte_identical(self, path: str):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())
        payload = b"\x89PNG\r\n\x1a\n" + bytes(range(256))

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            await sandbox.write_file(f"{_WORK}/{path}", payload, working_directory=_WORK)

            entry = await sandbox.stat_file(path, working_directory=_WORK)
            assert entry is not None
            assert entry.kind is EntryKind.FILE
            assert entry.size_bytes == len(payload)

            got = await sandbox.read_file(path, working_directory=_WORK, max_bytes=len(payload))
            assert got == payload

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_an_over_cap_output_is_refused(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            await sandbox.write_file(
                "/maf-sandbox/work/big.bin", b"x" * 5000, working_directory=_WORK
            )
            with pytest.raises(SandboxTransferCapExceeded):
                await sandbox.read_file("big.bin", working_directory=_WORK, max_bytes=100)

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_absence_is_the_engine_naming_the_path_and_a_gone_container_is_not(self):
        """Which failures a real daemon answers with, and which of them mean "not there".

        The offline suite pins the classification against messages this repository wrote
        down; what only a live engine can say is that they are still the messages. A
        container removed from under the sandbox is the failure the phrase gets borrowed by:
        `docker cp` answers about the container, naming no path, and reading that as absence
        would end the filesystem path check on every ancestor at once. Which call reports it
        is not the point and is not pinned — the freeze is the first thing a member asks the
        engine for, so a container that has gone is named there rather than by the stat.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            await sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK)

            assert await sandbox.stat_file("gone.txt", working_directory=_WORK) is None
            with pytest.raises(FileNotFoundError):
                await sandbox.read_file("gone.txt", working_directory=_WORK, max_bytes=1024)

            subprocess.run(
                ["docker", "rm", "-f", sandbox.container_name],
                capture_output=True,
                timeout=60,
                check=True,
            )
            with pytest.raises(RuntimeError) as raised:
                await sandbox.stat_file("gone.txt", working_directory=_WORK)
            assert "No such container" in str(raised.value)
            assert sandbox.container_name in str(raised.value)

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_a_symlinked_output_is_refused_at_stat_and_at_read(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            # A kind's first write creates the working directory (docker cp makes the parents);
            # exec's -w needs it to exist, exactly as it does for a real workload.
            await sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK)
            made = await sandbox.exec(
                ["ln", "-s", "/etc/passwd", "/maf-sandbox/work/link"],
                working_directory=_WORK,
                timeout=60,
            )
            assert made.exit_code == 0, made.stderr

            entry = await sandbox.stat_file("link", working_directory=_WORK)
            assert entry is not None
            assert entry.kind is EntryKind.SYMLINK  # never FILE

            with pytest.raises(OSError):
                await sandbox.read_file("link", working_directory=_WORK, max_bytes=1 << 20)

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_a_stat_or_read_through_a_symlinked_parent_is_refused(self):
        """``ln -sfn /etc /maf-sandbox/work/out``: the final entry stats as a regular file and reads /etc.

        The engine resolves the path daemon-side, so only the component walk sees the link.
        Both halves of the pull surface walk it: a stat moves no byte of ``/etc``, but it does
        report a type and a size from outside the working directory.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            await sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK)
            made = await sandbox.exec(
                ["ln", "-sfn", "/etc", "/maf-sandbox/work/out"], working_directory=_WORK, timeout=60
            )
            assert made.exit_code == 0, made.stderr

            # Through the unconfined stat the walk itself uses: this is the premise — a real
            # engine really does answer through the link — and the public surface now refuses it.
            escaped = await sandbox._stat_guest(f"{_WORK}/out/hostname", "out/hostname")
            assert escaped is not None
            assert escaped.kind is EntryKind.FILE  # the parent link is invisible here

            with pytest.raises(ValueError, match="real directory"):
                await sandbox.stat_file("out/hostname", working_directory=_WORK)
            with pytest.raises(ValueError, match="real directory"):
                await sandbox.read_file("out/hostname", working_directory=_WORK, max_bytes=1 << 20)

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_it_answers_the_shared_conformance_probes(self):
        """`maf_sandbox.conformance`, against a real engine — the suite's whole point.

        Everything else in this class is this backend's own reading of the rule. These probes
        are the reading every backend serving `FILES_OUT` is held to, planted through the public
        surface and attacked there, so what passes is the daemon's real resolution behaviour
        rather than a fake that agrees with whoever wrote it (#142, #214).

        The premise stays at home, in `test_docker_backend.py`: only this package can ask its
        unconfined `_stat_guest` whether the engine really does answer through the link.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            results = await assert_files_out_conformance(
                PosixGuestSubject(
                    sandbox=sandbox,
                    working_directory=_WORK,
                    capabilities=backend.declarations.capabilities,
                )
            )
            # The listing probes are skipped here and nowhere else: this backend does not
            # declare FILES_LIST, and a silent change to that would otherwise go green.
            skipped = {r.probe.name for r in results if r.skipped}
            assert skipped == {
                "listing-a-linked-directory",
                "listing-through-a-linked-parent",
                "listing-under-a-linked-ancestor",
                "a-listing-names-its-links",
            }

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestFilesInAgainstARealEngine:
    """`maf_sandbox.conformance`'s FILES_IN suite — the write surface, held to the shared probes."""

    def test_it_answers_the_files_in_probes(self):
        """`maf_sandbox.conformance`'s FILES_IN suite, against a real engine.

        The write surface this backend ships — tar in, `cp -` out — is what every kind's first
        act exercises, and the fidelity probes assert bytes, not shapes: a text-shaped hop in
        that transport corrupts a binary in-door in ways a caller cannot detect.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            results = await assert_files_in_conformance(
                PosixGuestSubject(
                    sandbox=sandbox,
                    working_directory=_WORK,
                    capabilities=backend.declarations.capabilities,
                )
            )
            assert not [r for r in results if r.skipped]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestTheFreezeAgainstARealEngine:
    """A guest flipping a component of the write path cannot redirect a frozen call.

    Two outcomes are legitimate under the freeze — the write lands under the working
    directory, or the check refuses the link — and neither is a redirect, which is what
    `/victim` answers for. The same loop **unpaused** is not asserted: a race probe can show
    a window exists and never that it is closed, so it would fail intermittently and pass for
    free.
    """

    _VICTIM = "/victim"
    #: Flips, then publishes the count by rename so a read can never catch it half-written.
    _FLIPPING = (
        "sh -c 'i=0; while :; do rm -rf parent; mkdir parent; rm -rf parent; "
        'ln -s /victim parent; i=$((i+1)); printf %s "$i" > /flips.tmp; mv /flips.tmp /flips; '
        "done' >/dev/null 2>&1 & while [ ! -f /flips ]; do sleep 0.05; done; echo flipping"
    )

    async def _flipping_guest(self, backend):
        """A sandbox whose guest is already attacking the write path, and its victim."""
        sandbox = await backend.acquire(_key(self.scope), _spec())
        await sandbox.exec(["mkdir", "-p", self._VICTIM], working_directory="/", timeout=30)
        started = await sandbox.exec(self._FLIPPING, working_directory=_WORK, timeout=30)
        assert started.stdout.strip() == "flipping", started
        return sandbox

    @staticmethod
    async def _flips(sandbox) -> int:
        """The guest's own pass count, read without taking a freeze of its own.

        Through `_copy_entry` rather than `read_file` deliberately: the reads that matter here
        happen *inside* a freeze this test is holding, and `read_file` would want its own.
        """
        result, info, offset = await sandbox._copy_entry("/flips", max_bytes=64)
        assert info is not None, result.stderr
        return int(result.stdout[offset : offset + info.size])

    def setup_method(self):
        self.scope = f"e2e-{uuid.uuid4()}"
        self.backend = DockerSandboxBackend(DockerSandboxConfig())

    def teardown_method(self):
        asyncio.run(self.backend.dispose_scope(self.scope, "thread-1"))

    def test_startup_waits_for_the_first_published_count(self, monkeypatch):
        monkeypatch.setattr(self, "_FLIPPING", self._FLIPPING.replace("i=0;", "sleep 2; i=0;", 1))

        async def scenario():
            sandbox = await self._flipping_guest(self.backend)
            assert await self._flips(sandbox) > 0

        asyncio.run(scenario())

    def test_a_flipping_parent_never_redirects_a_write(self):
        async def scenario() -> None:
            sandbox = await self._flipping_guest(self.backend)
            flips = await self._flips(sandbox)
            landed, refused = 0, 0
            for attempt in range(12):
                try:
                    await sandbox.write_file(
                        f"parent/landed-{attempt}", b"x", working_directory=_WORK
                    )
                    landed += 1
                except ValueError:
                    refused += 1
                assert _inspected("container", sandbox.container_name, "{{.State.Paused}}") == (
                    "false"
                )
                # A stopped flipper could make the redirect check pass vacuously. Check progress
                # after each write instead of using an aggregate floor tied to host call latency.
                later = await self._flips(sandbox)
                assert later > flips, f"the guest stopped flipping before write {attempt}"
                flips = later
            assert landed + refused == 12
            listed = await sandbox.exec(
                ["ls", "-A", self._VICTIM], working_directory="/", timeout=30
            )
            assert listed.stdout.strip() == ""

        asyncio.run(scenario())

    def test_a_frozen_guest_does_not_run_between_the_check_and_the_copy(self):
        """The mechanism itself: the freezer is the engine's, and nothing inside can lift it."""

        async def scenario() -> None:
            sandbox = await self._flipping_guest(self.backend)
            async with self.backend._frozen(sandbox.container_name):
                first = await self._flips(sandbox)
                await asyncio.sleep(1.0)
                assert await self._flips(sandbox) == first
            await asyncio.sleep(1.0)
            assert await self._flips(sandbox) > first

        asyncio.run(scenario())

    def test_a_cancelled_call_still_thaws(self):
        """The thaw is shielded, so the guest is not left frozen by a caller that went away."""

        async def scenario() -> None:
            sandbox = await self.backend.acquire(_key(self.scope), _spec())
            engine = sandbox._run

            async def slow(*args, **kwargs):
                if args[:2] == ("cp", "-"):
                    await asyncio.sleep(30)
                return await engine(*args, **kwargs)

            sandbox._run = slow
            writing = asyncio.create_task(
                sandbox.write_file("out.txt", b"x", working_directory=_WORK)
            )
            while _inspected("container", sandbox.container_name, "{{.State.Paused}}") != "true":
                await asyncio.sleep(0.1)
            writing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await writing
            assert _inspected("container", sandbox.container_name, "{{.State.Paused}}") == "false"
            assert not _Freezes.claims and not _Freezes.confirmed

        asyncio.run(scenario())

    def test_acquire_thaws_a_container_a_dead_host_left_frozen(self):
        """Warm reuse is the path that inherits one; a disposal would have taken the container."""

        async def scenario() -> None:
            sandbox = await self.backend.acquire(_key(self.scope), _spec())
            subprocess.run(["docker", "pause", sandbox.container_name], check=True, timeout=60)
            assert _inspected("container", sandbox.container_name, "{{.State.Paused}}") == "true"
            served = await self.backend.acquire(_key(self.scope), _spec())
            assert _inspected("container", served.container_name, "{{.State.Paused}}") == "false"
            ran = await served.exec(["echo", "thawed"], working_directory=_WORK, timeout=30)
            assert ran.stdout.strip() == "thawed"

        asyncio.run(scenario())


class TestExecAgainstARealEngine:
    """`maf_sandbox.conformance`'s EXEC suite — the run surface, held to the shared probes."""

    def test_it_answers_the_exec_probes_on_its_own_sandbox(self):
        """`maf_sandbox.conformance`'s EXEC suite, against a real engine.

        **On its own sandbox, acquired here**: the suite's last probe asserts the
        `TimeoutError` contract, and this backend discards the whole container to stop a hung
        command — the documented recovery, and the reason the sandbox cannot be shared with
        anything that runs after it. `dispose_scope` afterwards has to stay clean over a
        container the timeout already removed, which is half of what this test is for.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            results = await assert_exec_conformance(
                PosixGuestSubject(
                    sandbox=sandbox,
                    working_directory=_WORK,
                    capabilities=backend.declarations.capabilities,
                )
            )
            assert not [r for r in results if r.skipped]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestFilesDeleteAgainstARealEngine:
    """`maf_sandbox.conformance`'s FILES_DELETE suite — the removal rules, held to `rm` itself."""

    def test_it_answers_the_files_delete_probes(self):
        """`maf_sandbox.conformance`'s FILES_DELETE suite, against a real engine.

        This backend is the one that declared the capability, so the removal rules — a link
        removed never followed, a directory needing `recursive`, the working directory refused
        — are held to `rm`'s real behaviour rather than to this package's reading of it.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            results = await assert_files_delete_conformance(
                PosixGuestSubject(
                    sandbox=sandbox,
                    working_directory=_WORK,
                    capabilities=backend.declarations.capabilities,
                )
            )
            assert not [r for r in results if r.skipped]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestReachAgainstARealEngine:
    """`maf_sandbox.conformance`'s REACH suite — that neither file method outruns the guest.

    Against the root image, where the guest program's authority and the host's are the same
    one, so both probes pass having distinguished nothing. That is worth running: it holds the
    suite to answering *cleanly* on the image every other suite here uses, and a probe that
    started failing on a root guest would be a probe reading something other than authority.
    `TestAWorkDirTheImageGaveItsOwnUser` is where the same suite has something to find:
    a guest that is neither root nor locked out of `work_dir`.
    """

    def test_it_answers_the_reach_probes(self):
        if assert_reach_conformance is None:
            pytest.skip("this maf-sandbox predates the reach suite (< 0.35)")
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            # The narrowing does not cross into this closure; the assert re-establishes it.
            assert assert_reach_conformance is not None
            results = await assert_reach_conformance(
                PosixGuestSubject(
                    sandbox=sandbox,
                    working_directory=_WORK,
                    capabilities=backend.declarations.capabilities,
                )
            )
            assert not [r for r in results if r.skipped]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestReclaimAgainstARealEngine:
    """Assert the RECLAIM suite or its declaration gate across supported cores."""

    def test_it_answers_the_reclaim_probes(self):
        if assert_reclaim_conformance is None:
            pytest.skip("this maf-sandbox predates Sandbox.reclaim (< 0.23)")
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            # The narrowing does not cross into this closure; the assert re-establishes it,
            # and the coverage check wants the suite called by name.
            assert assert_reclaim_conformance is not None
            try:
                results = await assert_reclaim_conformance(
                    PosixGuestSubject(
                        sandbox=sandbox,
                        working_directory=_WORK,
                        capabilities=backend.declarations.capabilities,
                    )
                )
            except ValueError as refused:
                assert Capability.RECLAIM not in backend.declarations.capabilities
                assert "declares no RECLAIM" in str(refused)
            else:
                assert not [r for r in results if r.skipped]

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestCollectOutputsAgainstARealEngine:
    """The whole pull surface, end to end: a kind declares an output and it lands."""

    def test_collect_outputs_lands_a_declared_output_through_the_router(self):
        """Exercises `collect_outputs` — the glue over `stat_file`/`read_file` — against a real
        engine, which is the shape a diagram-style kind uses.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())
        router = SandboxRouter([backend], min_isolation=Isolation.CONTAINER)

        from maf_sandbox import Artifact, DeclaredOutput, LandedArtifact, OutputSink

        landed: list[Artifact] = []

        async def deliver(artifact: Artifact) -> LandedArtifact:
            landed.append(artifact)
            return LandedArtifact(name=artifact.name, display=artifact.name)

        spec = _spec(
            requires=frozenset({Capability.EXEC, Capability.FILES_IN, Capability.FILES_OUT}),
            declared_outputs=(DeclaredOutput(path="result.txt", media_type="text/plain"),),
            files_out=TransferLimits(
                max_bytes_per_file=1 << 20, max_total_bytes=1 << 20, max_files=4
            ),
        )

        async def scenario() -> None:
            sandbox = await router.acquire(_key(scope), spec)
            # Seed the working directory the way a real kind does — its first write_file is what
            # creates /maf-sandbox/work before any exec -w into it.
            await sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK)
            await sandbox.exec(
                ["sh", "-c", "echo rendered > result.txt"], working_directory=_WORK, timeout=60
            )
            results = await collect_outputs(sandbox, spec, sink=OutputSink(deliver=deliver))
            assert [r.name for r in results] == ["result.txt"]
            assert landed[0].content == b"rendered\n"
            assert landed[0].media_type == "text/plain"

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_a_calls_outputs_land_in_a_folder_the_model_reads_back(self):
        """The read-back composition against a real engine: a container writes a declared
        output, `make_file_store_sink` lands it under the host-minted call id, and the two
        read-back tools are what open it — the path a model takes, over a shipped store.

        The last assertion is the one the tools' own descriptions rest on: a listing names
        children, so the folder has to be joined back on before the bytes come out.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())
        router = SandboxRouter([backend], min_isolation=Isolation.CONTAINER)

        from agent_framework import InMemoryAgentFileStore
        from maf_sandbox import DeclaredOutput
        from maf_sandbox.maf import make_file_store_sink, sandbox_outputs_read_tools

        store = InMemoryAgentFileStore()
        listing, read = sandbox_outputs_read_tools(store)

        def body(tool: Any) -> Any:
            return getattr(tool, "func", tool)

        spec = _spec(
            requires=frozenset({Capability.EXEC, Capability.FILES_IN, Capability.FILES_OUT}),
            declared_outputs=(DeclaredOutput(path="result.txt", media_type="text/plain"),),
            files_out=TransferLimits(
                max_bytes_per_file=1 << 20, max_total_bytes=1 << 20, max_files=4
            ),
        )

        async def scenario() -> None:
            sandbox = await router.acquire(_key(scope), spec)
            await sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK)
            await sandbox.exec(
                ["sh", "-c", "echo rendered > result.txt"], working_directory=_WORK, timeout=60
            )
            landed = await collect_outputs(
                sandbox, spec, sink=make_file_store_sink(store), call_id="c0ffee"
            )

            assert [item.name for item in landed] == ["result.txt"]
            assert await body(listing)("") == [{"name": "c0ffee", "type": "directory"}]
            assert await body(listing)("c0ffee") == [{"name": "result.txt", "type": "file"}]
            assert await body(read)("c0ffee/result.txt") == "rendered\n"
            assert (await body(read)("result.txt")).startswith("Error: there is no file at")

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


def _network_present(name: str) -> bool:
    out = subprocess.run(
        ["docker", "network", "ls", "--filter", f"name=^{name}$", "--format", "{{.Name}}"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    return name in out.splitlines()


def _service_listening(container: str, *ports: int) -> None:
    """Wait until ``container`` listens on every one of ``ports``.

    Reads the kernel's socket tables instead of connecting: a one-shot ``nc -l`` would spend
    itself answering the probe.
    """
    wanted = {f"{port:04X}" for port in ports}
    deadline = time.monotonic() + 30
    while True:
        tables = subprocess.run(
            ["docker", "exec", container, "cat", "/proc/net/tcp", "/proc/net/tcp6"],
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout
        listening = {
            fields[1].rsplit(":", 1)[-1]
            for fields in (line.split() for line in tables.splitlines())
            if len(fields) > 3 and fields[3] == "0A"
        }
        if wanted <= listening:
            return
        if time.monotonic() > deadline:
            pytest.fail(f"{container} is not listening on {sorted(ports)}")
        time.sleep(0.2)


def _http_stub(port: int, response: str, *, ipv6: bool = False) -> str:
    """Shell serving ``response`` (``printf`` escapes) on ``port`` once each request head is read.

    A Go HTTP client drops a reply that arrives before its request is written.
    """
    handler = (
        'cr=$(printf "\\r"); while IFS= read -r line && [ "$line" != "$cr" ]; do :; done; '
        f"printf {shlex.quote(response)}"
    )
    bind = " -s ::" if ipv6 else ""
    return f"/bin/busybox nc -lk -p {port}{bind} -e /bin/sh -c {shlex.quote(handler)}"


def _inspected(kind: str, name: str, template: str) -> str:
    return subprocess.run(
        ["docker", *([] if kind == "container" else [kind]), "inspect", "-f", template, name],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()


class _OkHandler(http.server.BaseHTTPRequestHandler):
    """Answers any GET with 200, so a probe that reaches it is unambiguous."""

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's dispatch name
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"reached\n")

    def log_message(self, *args: object) -> None:
        """Silence: this server logs a line per probe to stderr otherwise."""


@contextlib.contextmanager
def _a_listener_on_every_host_address():
    """An HTTP server on ``0.0.0.0``, yielding its port — a host service a guest must not reach.

    Bound to every address on purpose: that is the shape Docker documents as reachable from a
    container through an addressed bridge, and the one an operator is least likely to think of
    as exposed to a sandbox.
    """
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), _OkHandler)  # noqa: S104
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.mark.skipif(
    not _PROXY_IMAGE,
    reason="needs MAF_SANDBOX_DOCKER_E2E_PROXY_IMAGE naming a built proxy image (and curl and openssl in the image)",
)
class TestAllowlistEgress:
    """An allowed host is reachable, a denied one is not, and a DNS lookup for a denied host
    does not leak — the negative controls the design requires include the DNS case.
    """

    def _config(self) -> DockerSandboxConfig:
        return DockerSandboxConfig(egress_proxy_image=_PROXY_IMAGE)

    def test_oversized_keys_acquire_and_drain_with_the_callers_key(self):
        key = SandboxKey(scope=f"e2e-{uuid.uuid4()}", thread_id="thread", agent_id="x" * 150_000)
        creator = DockerSandboxBackend(self._config())
        reader = DockerSandboxBackend(self._config())
        events = []
        reader.observe_egress(events.append)

        async def scenario():
            try:
                sandbox = await creator.acquire(
                    key, _spec(egress=Egress.ALLOWLIST, egress_allow=("example.com",))
                )
                result = await sandbox.exec(
                    ["curl", "-I", "--max-time", "10", "https://blocked.invalid"],
                    working_directory="/",
                    timeout=20,
                )
                assert result.exit_code != 0
                await reader._drain_attributed_proxy(sandbox.container_name)
                assert events == []
                creator.observe_egress(events.append)
                assert (await creator.dispose(key)) is None
                assert [event.key for event in events] == [key]
                assert [d.host for event in events for d in event.decisions] == ["blocked.invalid"]
            finally:
                await creator.dispose_scope(key.scope, key.thread_id)

        asyncio.run(scenario())

    def test_a_conversations_disposal_files_a_calls_window_under_that_call(self):
        """A disposal selects on scope, thread and agent, so it reaches a sandbox a call inside
        the conversation acquired — and the window is that call's, not the caller's."""
        scope = f"e2e-{uuid.uuid4()}"
        call = SandboxKey(scope=scope, thread_id="thread", agent_id="agent", call_id="call-1")
        conversation = SandboxKey(scope=scope, thread_id="thread", agent_id="agent")
        creator = DockerSandboxBackend(self._config())
        reader = DockerSandboxBackend(self._config())
        events = []
        reader.observe_egress(events.append)

        async def scenario():
            try:
                sandbox = await creator.acquire(
                    call, _spec(egress=Egress.ALLOWLIST, egress_allow=("example.com",))
                )
                result = await sandbox.exec(
                    ["curl", "-I", "--max-time", "10", "https://blocked.invalid"],
                    working_directory="/",
                    timeout=20,
                )
                assert result.exit_code != 0
                assert (await reader.dispose(conversation)) is None
                assert [event.key for event in events] == [call]
                assert [d.host for event in events for d in event.decisions] == ["blocked.invalid"]
            finally:
                await creator.dispose_scope(scope, conversation.thread_id)

        asyncio.run(scenario())

    @pytest.mark.parametrize("orphan", [False, True])
    def test_a_fresh_backend_reports_proxy_decisions_with_lossless_attribution(self, orphan):
        key = SandboxKey(
            scope=f"e2e-{uuid.uuid4()} / \u2603",
            thread_id="thread / 1",
            agent_id="agent" * 30,
        )
        creator = DockerSandboxBackend(self._config())
        reader = DockerSandboxBackend(self._config())
        events = []
        reader.observe_egress(events.append)

        async def scenario():
            try:
                sandbox = await creator.acquire(
                    key, _spec(egress=Egress.ALLOWLIST, egress_allow=("example.com",))
                )
                result = await sandbox.exec(
                    ["curl", "-I", "--max-time", "10", "https://blocked.invalid"],
                    working_directory="/",
                    timeout=20,
                )
                assert result.exit_code != 0
                if orphan:
                    assert (await creator._remove(sandbox.container_name)).removed
                assert (await reader.dispose_scope(key.scope, key.thread_id)).undisposed is None
                assert [event.key for event in events] == [key]
                assert [d.host for event in events for d in event.decisions] == ["blocked.invalid"]
                assert events[0].unreadable is None
            finally:
                await creator.dispose_scope(key.scope, key.thread_id)

        asyncio.run(scenario())

    def _curl_status(
        self,
        sandbox,
        url: str,
        *,
        method: str | None = None,
        force_proxy: bool = False,
        follow_redirects: bool = False,
    ) -> tuple[int, str]:
        args = ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "25"]
        if follow_redirects:
            args.append("--location")
        if method == "HEAD":
            args.append("--head")
        elif method is not None:
            args += ["-X", method]
        if force_proxy:
            args += ["--noproxy", "", "--proxy", f"http://{sandbox.container_name}-proxy:3128"]
        args.append(url)
        result = asyncio.run(
            sandbox.exec(
                args,
                working_directory=_WORK,
                timeout=45,
            )
        )
        if result.exit_code:
            print(f"curl exited with {result.exit_code}: {result.stderr}")
        return result.exit_code, result.stdout.strip()

    def test_allowed_reachable_denied_not_and_teardown_leaves_nothing(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(self._config())
        spec = _spec(egress=Egress.ALLOWLIST, egress_allow=("mcr.microsoft.com",))

        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        net = sandbox.container_name + "-net"
        # A kind's first write creates the working directory that exec -w needs.
        asyncio.run(sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK))
        try:
            assert _network_present(net)
            subject = PosixGuestSubject(
                sandbox=sandbox,
                working_directory=_WORK,
                capabilities=backend.declarations.capabilities,
            )
            asyncio.run(
                assert_egress_conformance(
                    subject,
                    allowed_url="https://mcr.microsoft.com/v2/",
                    denied_url="https://pypi.org/simple/",
                )
            )
            # A rejected CONNECT has no origin HTTP response for curl to report.
            _, denied_status = self._curl_status(sandbox, "https://pypi.org/simple/")
            assert denied_status == "000", denied_status
        finally:
            purged = asyncio.run(backend.dispose_scope(scope, "thread-1")).disposed
        assert purged == 1
        assert _names_on_the_machine(sandbox.container_name) == []
        assert not _network_present(net)

    def test_a_container_on_the_outbound_network_cannot_use_the_proxy(self):
        """The tunnel listens on the sandbox network only; its outbound address refuses."""
        assert _IMAGE is not None
        scope = f"e2e-{uuid.uuid4()}"
        config = self._config()
        backend = DockerSandboxBackend(config)
        spec = _spec(egress=Egress.ALLOWLIST, egress_allow=("mcr.microsoft.com",))
        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        proxy = sandbox.container_name + "-proxy"
        try:
            legs = json.loads(_inspected("container", proxy, "{{json .NetworkSettings.Networks}}"))
            internal = legs[sandbox.container_name + "-net"]["IPAddress"]
            outbound = legs[config.outbound_network]["IPAddress"]
            logs = subprocess.run(
                ["docker", "logs", proxy], capture_output=True, text=True, timeout=60, check=True
            )
            assert f'"addr":"{internal}:3128"' in logs.stdout + logs.stderr
            assert self._curl_status(sandbox, "https://mcr.microsoft.com/v2/") == (0, "200")
            # A refusal rather than a timeout: the probe reaches the proxy and nothing listens.
            probe = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    config.outbound_network,
                    "--entrypoint",
                    "curl",
                    _IMAGE,
                    "-sv",
                    "-o",
                    "/dev/null",
                    "--max-time",
                    "10",
                    "--proxy",
                    f"http://{outbound}:3128",
                    "https://mcr.microsoft.com/v2/",
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert probe.returncode == 7 and "Connection refused" in probe.stderr, probe
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_tls_method_path_and_plaintext_controls(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(self._config())
        spec = _spec(
            egress=Egress.ALLOWLIST,
            egress_allow=(EgressRule("mcr.microsoft.com", methods=("GET",), paths=("/v2/",)),),
        )
        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        try:
            allowed_code, allowed_status = self._curl_status(
                sandbox, "https://mcr.microsoft.com/v2/"
            )
            assert allowed_code == 0 and allowed_status == "200"
            assert (
                self._curl_status(sandbox, "https://mcr.microsoft.com/v2/", method="POST")[1]
                == "403"
            )
            inner_connect = asyncio.run(
                sandbox.exec(
                    [
                        "curl",
                        "--http1.1",
                        "-s",
                        "-o",
                        "/dev/null",
                        "-w",
                        "%{http_code}",
                        "--max-time",
                        "25",
                        "-X",
                        "CONNECT",
                        "--request-target",
                        "mcr.microsoft.com:443",
                        "https://mcr.microsoft.com/v2/",
                    ],
                    working_directory=_WORK,
                    timeout=45,
                )
            )
            assert inner_connect.stdout.strip() == "403", inner_connect
            assert self._curl_status(sandbox, "https://mcr.microsoft.com/other")[1] == "403"
            assert (
                self._curl_status(sandbox, "http://mcr.microsoft.com/v2/", force_proxy=True)[1]
                == "502"
            )
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_literal_star_method_does_not_allow_get(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(self._config())
        spec = _spec(
            egress=Egress.ALLOWLIST,
            egress_allow=(EgressRule("mcr.microsoft.com", methods=("*",), paths=("/v2/",)),),
        )
        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        try:
            assert self._curl_status(sandbox, "https://mcr.microsoft.com/v2/")[1] == "403"
            assert (
                self._curl_status(sandbox, "https://mcr.microsoft.com/v2/", method="*")[1] != "403"
            )
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_websocket_refusal_is_observed_as_a_denial(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(self._config())
        events = []
        backend.observe_egress(events.append)
        spec = _spec(
            egress=Egress.ALLOWLIST,
            egress_allow=(EgressRule("mcr.microsoft.com", methods=("GET",), paths=("/v2/",)),),
        )
        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        try:
            result = asyncio.run(
                sandbox.exec(
                    [
                        "curl",
                        "--http1.1",
                        "-s",
                        "-o",
                        "/dev/null",
                        "-w",
                        "%{http_code}",
                        "-H",
                        "Connection: Upgrade",
                        "-H",
                        "Upgrade: websocket",
                        "https://mcr.microsoft.com/v2/",
                    ],
                    working_directory=_WORK,
                    timeout=45,
                )
            )
            assert result.exit_code == 0 and result.stdout.strip() == "403"
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))
        assert [(d.decision, d.host, d.port) for e in events for d in e.decisions] == [
            ("DENY", "mcr.microsoft.com", 443)
        ]

    def test_public_tls_on_another_port_and_overlapping_wildcard_rules(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(self._config())
        spec = _spec(
            egress=Egress.ALLOWLIST,
            egress_allow=(
                EgressRule("*.badssl.com", methods=("GET",), paths=("/",)),
                EgressRule("tls-v1-2.badssl.com", methods=("HEAD",), paths=("/",)),
            ),
        )
        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        try:
            url = "https://tls-v1-2.badssl.com:1012/"
            assert self._curl_status(sandbox, url) == (0, "200")
            assert self._curl_status(sandbox, url, method="HEAD") == (0, "200")
            assert self._curl_status(sandbox, url, method="POST")[1] == "403"
            assert self._curl_status(sandbox, "https://badssl.com/")[1] == "000"
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))

    def test_private_plaintext_requires_the_host_opt_in_and_private_address(self):
        assert _PROXY_IMAGE is not None
        scope = f"e2e-{uuid.uuid4()}"
        network = f"maf-private-{uuid.uuid4().hex[:12]}"
        service = f"maf-private-service-{uuid.uuid4().hex[:12]}"
        subprocess.run(["docker", "network", "create", network], check=True, capture_output=True)
        allowed = DockerSandboxBackend(
            DockerSandboxConfig(
                egress_proxy_image=_PROXY_IMAGE,
                outbound_network=network,
                allow_private_http=True,
            )
        )
        default = DockerSandboxBackend(
            DockerSandboxConfig(egress_proxy_image=_PROXY_IMAGE, outbound_network=network)
        )
        key = _key(scope)
        spec = _spec(egress=Egress.ALLOWLIST, egress_allow=("private.test", "mcr.microsoft.com"))
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    service,
                    "--network",
                    network,
                    "--network-alias",
                    "private.test",
                    "--entrypoint",
                    "/bin/sh",
                    _PROXY_IMAGE,
                    "-c",
                    _http_stub(8080, "HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok")
                    + " & "
                    + _http_stub(
                        8081,
                        "HTTP/1.1 302 Found\\r\\nLocation: http://mcr.microsoft.com/v2/\\r\\n"
                        "Content-Length: 0\\r\\n\\r\\n",
                    ),
                ],
                check=True,
                capture_output=True,
            )
            _service_listening(service, 8080, 8081)
            sandbox = asyncio.run(allowed.acquire(key, spec))
            assert self._curl_status(
                sandbox, "http://private.test:8080/entrypoint.sh", force_proxy=True
            ) == (0, "200")
            assert (
                self._curl_status(sandbox, "http://mcr.microsoft.com/v2/", force_proxy=True)[1]
                == "502"
            )
            assert (
                self._curl_status(sandbox, "http://mcr.microsoft.com:443/v2/", force_proxy=True)[1]
                == "502"
            )
            assert (
                self._curl_status(
                    sandbox,
                    "http://private.test:8081/",
                    force_proxy=True,
                    follow_redirects=True,
                )[1]
                == "502"
            )
            sandbox = asyncio.run(default.acquire(key, spec))
            assert (
                self._curl_status(
                    sandbox, "http://private.test:8080/entrypoint.sh", force_proxy=True
                )[1]
                == "502"
            )
        finally:
            asyncio.run(allowed.dispose_scope(scope, "thread-1"))
            asyncio.run(default.dispose_scope(scope, "thread-1"))
            subprocess.run(["docker", "rm", "-f", service], check=False, capture_output=True)
            subprocess.run(["docker", "network", "rm", network], check=False, capture_output=True)

    @pytest.mark.parametrize("self_signed", [False, True], ids=["trusted", "self-signed"])
    def test_private_tls_validates_the_upstream_certificate(self, self_signed):
        assert _PROXY_IMAGE and _IMAGE
        scope = f"e2e-{uuid.uuid4()}"
        network = f"maf-private-{uuid.uuid4().hex[:12]}"
        service = f"maf-tls-relay-{uuid.uuid4().hex[:12]}"
        if self_signed:
            host = "untrusted.test"
            image = _IMAGE
            command = (
                "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=untrusted.test "
                "-addext subjectAltName=DNS:untrusted.test -keyout /tmp/key -out /tmp/cert && "
                "exec openssl s_server -accept 8443 -cert /tmp/cert -key /tmp/key -www"
            )
        else:
            host = "mcr.microsoft.com"
            image = _PROXY_IMAGE
            upstream = socket.gethostbyname(host)
            command = (
                f"printf '#!/bin/sh\\nexec /bin/busybox nc {upstream} 443\\n' >/tmp/relay; "
                "chmod +x /tmp/relay; exec /bin/busybox nc -lk -p 8443 -e /tmp/relay"
            )
        subprocess.run(["docker", "network", "create", network], check=True, capture_output=True)
        backend = DockerSandboxBackend(
            DockerSandboxConfig(egress_proxy_image=_PROXY_IMAGE, outbound_network=network)
        )
        spec = _spec(egress=Egress.ALLOWLIST, egress_allow=(host,))
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    service,
                    "--network",
                    network,
                    "--network-alias",
                    host,
                    "--entrypoint",
                    "/bin/sh",
                    image,
                    "-c",
                    command,
                ],
                check=True,
                capture_output=True,
            )
            _service_listening(service, 8443)
            sandbox = asyncio.run(backend.acquire(_key(scope), spec))
            result = self._curl_status(sandbox, f"https://{host}:8443/v2/")
            if self_signed:
                # A timeout or EOF also produces a 502. This proxy serves just this request.
                logs = subprocess.check_output(
                    ["docker", "logs", sandbox.container_name + "-proxy"], timeout=60
                ).decode()
                assert result == (0, "502"), logs
                assert "x509: certificate signed by unknown authority" in logs, logs
            else:
                assert result == (0, "200")
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))
            subprocess.run(["docker", "rm", "-f", service], check=False, capture_output=True)
            subprocess.run(["docker", "network", "rm", network], check=False, capture_output=True)

    def test_selected_ipv6_addresses_allow_private_http_and_tls_but_deny_special_ranges(self):
        assert _PROXY_IMAGE is not None
        scope = f"e2e-{uuid.uuid4()}"
        suffix = uuid.uuid4().hex[:12]
        network = f"maf-ipv6-{suffix}"
        http_service = f"maf-http-{suffix}"
        tls_service = f"maf-tls-{suffix}"
        upstream = socket.gethostbyname("mcr.microsoft.com")
        relay = (
            f"printf '#!/bin/sh\\nexec /bin/busybox nc {upstream} 443\\n' >/tmp/relay; "
            "chmod +x /tmp/relay; exec /bin/busybox nc -lk -p 8443 -s :: -e /tmp/relay"
        )
        backend = DockerSandboxBackend(
            DockerSandboxConfig(
                egress_proxy_image=_PROXY_IMAGE,
                outbound_network=network,
                allow_private_http=True,
            )
        )
        events = []
        backend.observe_egress(events.append)
        spec = _spec(
            egress=Egress.ALLOWLIST,
            egress_allow=(
                "private.test",
                "mcr.microsoft.com",
                "loopback.test",
                "linklocal.test",
                "metadata.test",
                "interface.test",
                "gateway4.test",
                "gateway6.test",
            ),
        )
        subprocess.run(
            [
                "docker",
                "network",
                "create",
                "--ipv6",
                "--subnet",
                f"fd42:1407:{suffix[:4]}::/64",
                network,
            ],
            check=True,
            capture_output=True,
        )
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    http_service,
                    "--network",
                    network,
                    "--entrypoint",
                    "/bin/sh",
                    _PROXY_IMAGE,
                    "-c",
                    _http_stub(
                        8080, "HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok", ipv6=True
                    ),
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    tls_service,
                    "--network",
                    network,
                    "--entrypoint",
                    "/bin/sh",
                    _PROXY_IMAGE,
                    "-c",
                    relay,
                ],
                check=True,
                capture_output=True,
            )
            _service_listening(http_service, 8080)
            _service_listening(tls_service, 8443)
            sandbox = asyncio.run(backend.acquire(_key(scope), spec))
            proxy = sandbox.container_name + "-proxy"

            def v6_address(name: str) -> str:
                inspected = json.loads(subprocess.check_output(["docker", "inspect", name]))
                address = inspected[0]["NetworkSettings"]["Networks"][network]["GlobalIPv6Address"]
                assert ipaddress.ip_address(address).version == 6
                return address

            entries = {
                "private.test": v6_address(http_service),
                "mcr.microsoft.com": v6_address(tls_service),
                "loopback.test": "::1",
                "linklocal.test": "fe80::1",
                "metadata.test": "fd00:ec2::254",
                "interface.test": v6_address(proxy),
            }
            # The endpoint, not IPAM: Engine 28 leaves a named subnet's gateway out of IPAM.
            endpoint = json.loads(subprocess.check_output(["docker", "inspect", proxy]))[0][
                "NetworkSettings"
            ]["Networks"][network]
            entries["gateway4.test"] = endpoint["Gateway"]
            entries["gateway6.test"] = endpoint["IPv6Gateway"]
            subprocess.run(
                ["docker", "exec", "-i", "-u", "0", proxy, "/bin/sh", "-c", "cat >> /etc/hosts"],
                input="".join(f"{address} {host}\n" for host, address in entries.items()),
                text=True,
                check=True,
                capture_output=True,
            )
            assert self._curl_status(sandbox, "http://private.test:8080/", force_proxy=True) == (
                0,
                "200",
            )
            assert self._curl_status(sandbox, "https://mcr.microsoft.com:8443/v2/") == (0, "200")
            for host in (
                "loopback.test",
                "linklocal.test",
                "metadata.test",
                "interface.test",
                "gateway4.test",
                "gateway6.test",
            ):
                assert (
                    self._curl_status(sandbox, f"http://{host}:8080/", force_proxy=True)[1] == "502"
                )
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))
            for service in (http_service, tls_service):
                subprocess.run(["docker", "rm", "-f", service], check=False, capture_output=True)
            subprocess.run(["docker", "network", "rm", network], check=False, capture_output=True)
        assert {(d.decision, d.host) for e in events for d in e.decisions} >= {
            ("ALLOW", "private.test"),
            ("ALLOW", "mcr.microsoft.com"),
            ("DENY", "loopback.test"),
            ("DENY", "linklocal.test"),
            ("DENY", "metadata.test"),
            ("DENY", "interface.test"),
            ("DENY", "gateway4.test"),
            ("DENY", "gateway6.test"),
        }

    def test_private_http_exception_is_rechecked_after_dns_changes(self):
        assert _PROXY_IMAGE is not None
        scope = f"e2e-{uuid.uuid4()}"
        private_network = f"maf-private-{uuid.uuid4().hex[:12]}"
        other_network = f"maf-rebind-{uuid.uuid4().hex[:12]}"
        first_service = f"maf-private-service-{uuid.uuid4().hex[:12]}"
        second_service = f"maf-rebound-service-{uuid.uuid4().hex[:12]}"
        response = _http_stub(8080, "HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok")

        def start_service(name: str, network: str) -> None:
            assert _PROXY_IMAGE is not None
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    name,
                    "--network",
                    network,
                    "--network-alias",
                    "private.test",
                    "--entrypoint",
                    "/bin/sh",
                    _PROXY_IMAGE,
                    "-c",
                    response,
                ],
                check=True,
                capture_output=True,
            )
            _service_listening(name, 8080)

        backend = DockerSandboxBackend(
            DockerSandboxConfig(
                egress_proxy_image=_PROXY_IMAGE,
                outbound_network=private_network,
                allow_private_http=True,
            )
        )
        spec = _spec(egress=Egress.ALLOWLIST, egress_allow=("private.test",))
        try:
            subprocess.run(
                ["docker", "network", "create", private_network], check=True, capture_output=True
            )
            subprocess.run(
                ["docker", "network", "create", "--subnet", "203.0.113.0/24", other_network],
                check=True,
                capture_output=True,
            )
            start_service(first_service, private_network)
            sandbox = asyncio.run(backend.acquire(_key(scope), spec))
            assert self._curl_status(sandbox, "http://private.test:8080/", force_proxy=True) == (
                0,
                "200",
            )
            proxy = sandbox.container_name + "-proxy"
            subprocess.run(
                ["docker", "network", "connect", other_network, proxy],
                check=True,
                capture_output=True,
            )
            subprocess.run(["docker", "rm", "-f", first_service], check=True, capture_output=True)
            start_service(second_service, other_network)
            for _ in range(5):
                status = self._curl_status(sandbox, "http://private.test:8080/", force_proxy=True)
                logs = subprocess.check_output(["docker", "logs", proxy]).decode()
                if "plaintext HTTP requires a private upstream address" in logs:
                    assert status[1] == "502"
                    break
                time.sleep(1)
            else:
                pytest.fail("the proxy did not classify the newly resolved address")
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))
            for service in (first_service, second_service):
                subprocess.run(["docker", "rm", "-f", service], check=False, capture_output=True)
            for network in (private_network, other_network):
                subprocess.run(
                    ["docker", "network", "rm", network], check=False, capture_output=True
                )

    def test_the_bridge_holds_no_host_address_so_neither_direction_crosses(self):
        """The allowlist is only the workload's whole egress if the bridge has no host address.

        With one, Docker routes both ways around the proxy: the guest reaches host services
        bound to a wildcard address, and the host reaches any port inside the container.

        **Both probes need the test process in the daemon's own network namespace**, which is
        the ``docker-e2e`` runner and any rootful Linux engine. Against a Docker Desktop VM,
        or a rootless daemon whose bridge lives inside RootlessKit's own network namespace,
        the test passes without proving anything, because the process is outside the namespace
        the bridge is in — the mechanism assertions at the end are what still bite there.

        The guest-to-host probe carries a positive control, since a listener that never came up
        would answer ``000`` for a reason that has nothing to do with the bridge.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(self._config())
        spec = _spec(egress=Egress.ALLOWLIST, egress_allow=("mcr.microsoft.com",))

        sandbox = asyncio.run(backend.acquire(_key(scope), spec))
        net = sandbox.container_name + "-net"
        asyncio.run(sandbox.write_file("/maf-sandbox/work/.keep", "", working_directory=_WORK))
        try:
            # Behaviour first, mechanism after: what this holds the backend to is that neither
            # direction crosses, and the option that currently achieves it is the explanation.
            # As JSON rather than a `range` template: a dual-stack network has one entry per
            # family and a template concatenates them into a value that parses as neither.
            # The IPv4 entry is chosen by family, not position, since IPv6 comes first there.
            ipam = json.loads(_inspected("network", net, "{{json .IPAM.Config}}"))
            v4 = next(e for e in ipam if ipaddress.ip_network(e["Subnet"]).version == 4)
            # Where the bridge would hold an address if it held one, so the probe targets the
            # same place before and after the option rather than a mechanism-shaped absence.
            bridge = str(ipaddress.ip_network(v4["Subnet"]).network_address + 1)

            with _a_listener_on_every_host_address() as port:
                with socket.create_connection(("127.0.0.1", port), timeout=10):
                    pass  # the control: the server is up and serving on this host
                _, status = self._curl_status(sandbox, f"http://{bridge}:{port}/")
                assert status == "000", f"the guest reached a host service at {bridge}:{port}"

            guest_ip = _inspected(
                "container",
                sandbox.container_name,
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            )
            assert guest_ip, "the workload has no address on its own network"
            # No listener is planted, and none is needed: a refusal is the finding. The guest's
            # stack answers a port nothing holds with a reset, so ECONNREFUSED means the packet
            # arrived and the host routes to the container. An unroutable address cannot
            # produce it — measured as a timeout instead — so the errno is the whole assertion.
            with pytest.raises(OSError) as refused:
                with socket.create_connection((guest_ip, 8080), timeout=5):
                    pass
            assert refused.value.errno != errno.ECONNREFUSED, (
                f"the host routed to the guest at {guest_ip}"
            )

            # The mechanism behind both, and read as the effect rather than as the request:
            # `.Options` echoes back what the network was created with whether or not the
            # daemon acted on it, so IPAM is the only place that says where the bridge ended
            # up. An addressed network carries a `Gateway` in every entry, so asking for its
            # absence holds on a dual-stack network as well as a single-stack one.
            assert all(not entry.get("Gateway") for entry in ipam), ipam
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestWhetherThisBackendCouldServeHostTools:
    """Measures the one thing `Capability.HOST_TOOLS` would be a claim about here (#365).

    That capability is the only member of the enum with no backend method behind it: the
    transport is composed by the kind out of `exec`, `write_file`, `stat_file` and `read_file`,
    all covered by capabilities this backend already declares. What a backend would be adding is
    that its `exec` **detaches** — that a process started by one call outlives it and is still
    observable from the next — because `host_tool_calls_over_exec` is built on exactly that. The
    launcher returns immediately by design, and the appearance of the exit-code file is the only
    thing that tells the supervisor the run is over.

    Nothing here declares anything. This answers whether docker *could*, against a real engine.
    """

    def test_the_guest_has_what_the_launcher_needs(self):
        """What the shipped `launcher_script` runs on, and nothing more.

        Deliberately not the interpreter: `launcher_script` takes that as a parameter, so which
        one a guest needs is the kind's requirement — codeact wants `python3` for its shim —
        and asserting it here would fail a backend over something `HOST_TOOLS` does not claim.
        A separate probe from the one below so a failure says which assumption broke.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            try:
                # The work directory is not in the image; the real flow creates it by writing
                # the program before it execs anything, so do the same rather than depend on
                # some earlier test having left it behind.
                await sandbox.write_file(f"{_WORK}/probe/.keep", "", working_directory=_WORK)
                result = await sandbox.exec(
                    'for t in sh nohup printf mv; do command -v "$t" >/dev/null || echo "$t"; done',
                    working_directory=_WORK,
                    timeout=60,
                )
                assert result.exit_code == 0, result.stderr
                assert result.stdout.split() == [], (
                    f"the image is missing {result.stdout.split()}, so the shipped launcher "
                    f"cannot run here even if exec detaches"
                )
            finally:
                await backend.dispose(_key(scope))

        asyncio.run(scenario())

    def test_a_detached_program_outlives_the_exec_that_started_it(self):
        """The real `launcher_script`, not an approximation of it, so this measures what would
        actually ship.

        Two facts, and only the pair discriminates. The exit marker must be **absent** when the
        launcher's exec returns — otherwise the exec waited for the program and the transport
        would deadlock against a supervisor that has not started — and it must **appear**
        afterwards, which is the survival this whole question is about.

        The program is shell rather than Python: whether `exec` detaches is a property of
        the backend, and pinning it to the interpreter the shim happens to need would
        report an image without Python as a backend that cannot detach. What the image
        must carry is the probe above.
        """
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())
        layout = guest_run_layout(f"{_WORK}/{uuid.uuid4().hex[:12]}")
        program_seconds = 5

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            try:
                await sandbox.write_file(
                    layout.program,
                    f"sleep {program_seconds}\necho the program finished\n",
                    working_directory=_WORK,
                )
                await sandbox.write_file(
                    layout.launcher,
                    launcher_script(layout, interpreter="sh"),
                    working_directory=_WORK,
                )

                loop = asyncio.get_running_loop()
                started = loop.time()
                launched = await sandbox.exec(
                    f"sh {layout.launcher}", working_directory=_WORK, timeout=60
                )
                returned_after = loop.time() - started
                assert launched.exit_code == 0, launched.stderr

                early = await sandbox.stat_file(layout.exit_code, working_directory=_WORK)
                assert early is None, (
                    f"the launcher's exec returned after {returned_after:.1f}s with the run "
                    f"already over, so it waited for the program instead of detaching — the "
                    f"supervisor would never see the program start"
                )

                deadline = loop.time() + program_seconds + 30
                entry = None
                while loop.time() < deadline:
                    entry = await sandbox.stat_file(layout.exit_code, working_directory=_WORK)
                    if entry is not None:
                        break
                    await asyncio.sleep(0.5)

                assert entry is not None, (
                    f"no exit marker after {program_seconds + 30}s: the detached program did "
                    f"not survive the exec that started it, so this backend cannot serve "
                    f"HOST_TOOLS over the shipped transport"
                )
                code = await sandbox.read_file(
                    layout.exit_code, working_directory=_WORK, max_bytes=64
                )
                assert code.decode().strip() == "0", f"the program did not end cleanly: {code!r}"

                # The marker alone only proves the launcher reached its last line. This proves
                # the program itself ran to completion behind it.
                output = await sandbox.read_file(
                    layout.output, working_directory=_WORK, max_bytes=1 << 16
                )
                assert output.decode().strip() == "the program finished", output
            finally:
                await backend.dispose(_key(scope))

        asyncio.run(scenario())


class TestWhatOnlyARealRunawayCanSettle:
    """A live runaway timed out through `host_tool_calls_over_exec` is gone when it returns.

    It proves both the process and the transport files are really gone in a container.
    """

    def test_a_runaway_is_dead_and_its_files_are_gone_when_the_call_returns(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())
        layout = guest_run_layout(f"{_WORK}/{uuid.uuid4().hex[:12]}")

        async def scenario() -> None:
            sandbox = await backend.acquire(_key(scope), _spec())
            try:
                # The program records its own pid in `work`, which the transport does not
                # reclaim, so the check below needs nothing beyond the `kill` this transport
                # already requires. `pgrep` would be wrong twice over: absent on a minimal
                # image it takes the `|| echo gone` branch and passes without checking
                # anything, and `-f` matches the probe's own command line.
                await sandbox.write_file(
                    layout.program,
                    f"echo $$ > {layout.work}/program.pid\nwhile true; do :; done\n",
                    working_directory=_WORK,
                )
                await sandbox.write_file(layout.shim, "", working_directory=_WORK)

                with pytest.raises(SandboxProgramTimeout) as expired:
                    await host_tool_calls_over_exec(
                        sandbox,
                        HostToolRun(HostToolRegistry()),
                        layout,
                        timeout=5.0,
                        poll_interval=0.5,
                        interpreter="sh",
                    )

                # 1. It says it stopped the program: `signal` is whether the kill landed,
                #    `reach` how wide it went. "nothing" would mean nothing was stopped.
                assert expired.value.signal == "sent", expired.value
                assert expired.value.reach in {"group", "program"}, expired.value

                # 2. And it is true of the process itself. Read the pid the program wrote,
                #    then ask the kernel — a missing file or an unreadable pid fails here
                #    rather than reading as success.
                recorded = await sandbox.exec(
                    f"cat {layout.work}/program.pid",
                    working_directory=_WORK,
                    timeout=60,
                )
                assert recorded.exit_code == 0, (
                    f"the program never recorded its pid, so this proves nothing: "
                    f"{recorded.stderr!r}"
                )
                pid = recorded.stdout.strip()
                assert pid.isdigit(), f"not a pid: {pid!r}"

                alive = await sandbox.exec(
                    (
                        f"if kill -0 {pid} 2>/dev/null; then "
                        f"state=$(awk '/^State:/ {{print $2}}' /proc/{pid}/status 2>/dev/null || true); "
                        f'if [ "$state" = Z ]; then echo gone; '
                        f'elif [ -n "$state" ]; then echo alive; '
                        f"else echo gone; fi; "
                        f"else echo gone; fi"
                    ),
                    working_directory=_WORK,
                    timeout=60,
                )
                assert alive.stdout.strip() == "gone", (
                    f"pid {pid} survived a timeout the transport reported as signalled"
                )

                # 3. The transport's own files are gone from the filesystem, not just from a
                #    list of commands somebody issued.
                served = posixpath.dirname(layout.shim)
                listed = await sandbox.exec(
                    f"if [ -d {served} ]; then ls -A {served}; else :; fi",
                    working_directory=_WORK,
                    timeout=60,
                )
                assert listed.exit_code == 0, (
                    f"could not inspect transport directory {served}: {listed.stderr!r}"
                )
                assert listed.stdout.strip() == "", (
                    f"the transport left files behind in {served}: {listed.stdout!r}"
                )
            finally:
                await backend.dispose(_key(scope))

        asyncio.run(scenario())


def test_instance_disposal_conforms_against_engine_inventory():
    from maf_sandbox.conformance import assert_instance_disposal_conformance

    from maf_sandbox_docker._backend import _sandbox_labels

    backend = DockerSandboxBackend(DockerSandboxConfig())
    key = _key(f"e2e-instance-{uuid.uuid4()}")
    spec = _spec()

    async def create(kind, variant):
        selected = SandboxSpec(kind=kind, image=_IMAGE)
        name = _container_name(key, kind, variant)
        args = ["run", "-d", "--name", name, "--network", "none"]
        for label, value in _sandbox_labels(key, selected).items():
            args += ["--label", f"{label}={value}"]
        args += [str(_IMAGE), "sleep", "infinity"]
        created = await backend._docker(*args, timeout=60)
        assert created.returncode == 0
        identity = created.stdout.decode().strip()
        inspected = await backend._inspect_disposal_target(identity)
        assert inspected is not None
        return str(inspected["Id"])

    async def exists(identity):
        return await backend._inspect_disposal_target(identity) is not None

    async def scenario():
        try:
            target = await create(spec.kind, "target")
            same_kind = await create(spec.kind, "sibling")
            other_kind = await create("sibling-kind", "")
            await assert_instance_disposal_conformance(
                backend,
                key,
                spec.kind,
                target,
                [same_kind, other_kind],
                exists,
            )
            replacement = await create(spec.kind, "target")
            assert replacement != target
            assert await backend.dispose(key, kind=spec.kind, instance_id=target) is None
            assert await exists(replacement)
            assert await exists(same_kind) and await exists(other_kind)
        finally:
            assert await backend.dispose(key) is None

    asyncio.run(scenario())


@pytest.mark.parametrize("override", [None, "/image/custom-base"])
def test_relative_storage_base_conformance(override):
    from dataclasses import replace

    from maf_sandbox.conformance import assert_storage_base_conformance

    scope = f"e2e-{uuid.uuid4()}"
    backend = DockerSandboxBackend(DockerSandboxConfig())

    async def scenario():
        spec = replace(_spec(), work_dir=override)
        first = await backend.acquire(_key(scope), spec)
        await assert_storage_base_conformance(first, backend.declarations.capabilities)
        await first.write_file("kept", b"warm", working_directory=".")
        stopped = await backend._docker("stop", first.instance_id, timeout=30)
        assert stopped.returncode == 0
        resumed = DockerSandboxBackend(DockerSandboxConfig())
        with pytest.raises(ValueError, match="storage base"):
            await resumed.acquire(_key(scope), replace(spec, work_dir="/other/base"))
        assert not await resumed._is_running(first.container_name)
        second = await resumed.acquire(_key(scope), spec)
        assert first.instance_id == second.instance_id
        assert await second.read_file("kept", working_directory=".", max_bytes=4) == b"warm"

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(backend.dispose_scope(scope, "thread-1"))


class TestTheCallScopeAgainstARealEngine:
    """`maf_sandbox.conformance`'s CALL_SCOPE suite — the half a declaration cannot prove.

    This backend declares `IsolationScope.CALL`, and what entitles it to is that the key's
    `call_id` reaches the container name, the registry entry and the disposal's label filter.
    Every one of those is invisible to the offline tests, which answer a listing from what the
    fake is holding and read no `--filter label=` at all. So the property that two acquires
    differing only in `call_id` are two containers, and that ending one leaves the other
    running, is measured here against a real daemon or nowhere.
    """

    def test_it_answers_the_call_scope_probes(self):
        scope = f"e2e-{uuid.uuid4()}"
        backend = DockerSandboxBackend(DockerSandboxConfig())
        spec = _spec()
        first = SandboxKey(
            scope=scope, thread_id="thread-1", agent_id="devops-engineer", call_id="call-a"
        )
        second = SandboxKey(
            scope=scope, thread_id="thread-1", agent_id="devops-engineer", call_id="call-b"
        )

        def subject_over(sandbox: Any) -> PosixGuestSubject:
            return PosixGuestSubject(
                sandbox=sandbox,
                working_directory=_WORK,
                capabilities=backend.declarations.capabilities,
            )

        async def scenario() -> None:
            sandbox = await backend.acquire(first, spec)

            async def acquire_another() -> PosixGuestSubject:
                return subject_over(await backend.acquire(second, spec))

            async def dispose_this_call() -> None:
                failure = await backend.dispose(first, kind=spec.kind)
                if failure is not None:
                    raise AssertionError(f"the call's own container was not deleted: {failure}")

            async def dispose_the_other() -> None:
                await backend.dispose(second, kind=spec.kind)

            results = await assert_call_scope_conformance(
                subject_over(sandbox), acquire_another, dispose_this_call, dispose_the_other
            )
            # FILES_LIST is the one this backend does not declare, so its probe skips; every
            # other probe here has to have run, or the suite passed having attacked nothing.
            skipped = {r.probe.name for r in results if r.skipped}
            assert skipped == {"the-listing-holds-only-this-calls-files"}

        try:
            asyncio.run(scenario())
        finally:
            asyncio.run(backend.dispose_scope(scope, "thread-1"))


@pytest.mark.parametrize("stopped", [False, True])
def test_explicit_capabilities_and_reuse_policy(stopped):
    config = DockerSandboxConfig(cap_drop_all=True, cap_add=("CHOWN", "DAC_OVERRIDE"))
    backend = DockerSandboxBackend(config)
    changed = DockerSandboxBackend(DockerSandboxConfig(cap_drop_all=True, cap_add=("CHOWN",)))
    key = SandboxKey(
        f"e2e-capabilities-{uuid.uuid4()}", "thread", "agent", call_id=uuid.uuid4().hex
    )
    spec = _spec()

    async def scenario():
        try:
            sandbox = await backend.acquire(key, spec)
            status = await sandbox.exec(
                ["cat", "/proc/self/status"], working_directory=_WORK, timeout=30
            )
            assert status.exit_code == 0
            fields = dict(line.split(":", 1) for line in status.stdout.splitlines())
            assert int(fields["CapEff"], 16) == 3
            assert int(fields["CapBnd"], 16) == 3
            reused = await backend.acquire(key, spec)
            assert reused.instance_id == sandbox.instance_id
            if stopped:
                result = await backend._docker("stop", sandbox.container_name, timeout=30)
                assert result.returncode == 0
            with pytest.raises(ValueError, match="different capability policy"):
                await changed.acquire(key, spec)
            state = await backend._docker(
                "inspect", "-f", "{{.State.Running}}", sandbox.container_name, timeout=30
            )
            assert state.stdout.strip() == (b"false" if stopped else b"true")
        finally:
            assert await backend.dispose(key) is None

    asyncio.run(scenario())
    assert not _names_on_the_machine(_container_name(key, spec.kind))
