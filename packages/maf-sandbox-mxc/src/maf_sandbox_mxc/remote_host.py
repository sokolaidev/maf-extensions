"""Opt-in native host adapter for coordinator-bound scratch reservations."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from . import physical, remote_scratch
from .host_call import bounded_result_size, digest
from .host_call import execute as execute
from .host_store import CHUNK as CHUNK
from .host_store import Refused, _name  # pyright: ignore[reportPrivateUsage]
from .native_journal import NativeJournal, audit_root
from .process_identity import Identity, terminate
from .remote_api import Client, Session
from .remote_authority import Authority, Fence, Owner
from .shared_store import PATH_BYTES as PATH_BYTES
from .shared_store import ScratchLimits, SharedStore
from .workspaces import LocalMxcWorkspaces, MxcWorkspaces


class Host:
    """Keep one host incarnation's local journal; only trusted controllers invoke cleanup."""

    def __init__(
        self,
        root: Path,
        host: str,
        boot: str,
        session: str,
        config: Session,
        scratch: remote_scratch.Policy,
        storage: physical.Policy,
        *,
        owner: Owner | None = None,
        workspaces: MxcWorkspaces = LocalMxcWorkspaces(),
    ):
        self.root = root
        self.host, self.boot, self.session = (_name(v) for v in (host, boot, session))
        self.config, self.scratch, self.storage = config, scratch, storage
        self.workspaces = workspaces
        self.owner = owner
        if owner is not None:
            Authority._decode_owner(Authority._encode(owner))  # pyright: ignore[reportPrivateUsage]
            if (owner.session, owner.resource.host, owner.resource.boot, owner.profile) != (
                self.session,
                self.host,
                self.boot,
                config.digest,
            ) or config.profile.get("policy") != "closed":
                raise Refused("generation journal requires a matching closed-network owner")

    def _store(self, *, provision: bool = False) -> SharedStore:
        return SharedStore(
            self.root,
            self.session,
            {
                **({"owner": Authority._encode(self.owner)} if self.owner is not None else {}),  # pyright: ignore[reportPrivateUsage]
                "adapter": "remote-native-v1",
                "host": self.host,
                "boot": self.boot,
                "remote_profile": self.config.digest,
                "scratch": json.dumps(asdict(self.scratch), sort_keys=True),
            },
            self.config.limits,
            physical_policy=self.storage,
            workspaces=self.workspaces,
            prelaunch_recovery=True,
            existing_only=self.owner is not None and not provision,
        )

    def _binding(self, receipt: remote_scratch.Receipt) -> bytes:
        owner = Authority._decode_owner(receipt.owner)  # pyright: ignore[reportPrivateUsage]
        _name(receipt.call)
        if (
            (owner.session, owner.resource.host, owner.resource.boot, owner.profile)
            != (self.session, self.host, self.boot, self.config.digest)
            or (self.owner is not None and owner != self.owner)
            or not re.fullmatch(r"[0-9a-f]{32}", receipt.token)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt.request)
            or type(receipt.bytes) is not int
            or type(receipt.entries) is not int
            or (receipt.bytes, receipt.entries) != (self.scratch.bytes, self.scratch.entries)
        ):
            raise Refused("native scratch receipt binding differs")
        return json.dumps(asdict(receipt), sort_keys=True).encode()

    def _bounds(self, code: bytes, output_limit: int) -> None:
        limits = self.config.limits
        if len(code) > 65536 or type(output_limit) is not int or not 0 < output_limit <= CHUNK:
            raise Refused("request or output limit exceeds native bounds")
        if bounded_result_size(output_limit) > limits.result_bytes:
            raise Refused("maximum serialized result exceeds the result allowance")
        if (
            self.scratch.bytes
            < 2 * limits.checkpoint_bytes + 2 * CHUNK + output_limit + len(code) + 1024
            or self.scratch.entries < 2 * limits.files * (PATH_BYTES // 2 + 1) + 14
        ):
            raise Refused("scratch allowance cannot cover bounded native execution")

    def call(
        self,
        client: Client,
        owner: str,
        call: str,
        code: bytes,
        helper: Path,
        startup: Path,
        output_limit: int,
        boundary: Callable[[str], None] = lambda _: None,
    ) -> bytes:
        """Return committed results; leave both charges for explicit trusted reconciliation."""
        self._bounds(code, output_limit)
        admitted = client.call_result(
            "begin", self.session, owner, call, code, result_bytes=self.config.limits.result_bytes
        )
        if isinstance(admitted["result"], bytes):
            return admitted["result"]
        try:
            receipt = remote_scratch.Receipt(**admitted["scratch"])
        except (KeyError, TypeError) as error:
            raise Refused("coordinator did not provide a scratch receipt") from error
        if receipt.owner != owner or receipt.call != call:
            raise Refused("coordinator scratch admission differs")
        return self.execute(client, receipt, code, helper, startup, output_limit, boundary)

    def execute(
        self,
        client: Client,
        receipt: remote_scratch.Receipt,
        code: bytes,
        helper: Path,
        startup: Path,
        output_limit: int,
        boundary: Callable[[str], None] = lambda _: None,
    ) -> bytes:
        """Consume a receipt once; replayed or interrupted local identities cannot launch."""
        self._bounds(code, output_limit)
        if digest(helper) != self.config.profile.get("helper") or digest(
            startup / "index.json"
        ) != self.config.profile.get("startup_index"):
            raise Refused("native runtime differs from pinned profile")

        def native(base: Path, work: Path, restoring: bool, journal: NativeJournal) -> bytes:
            return execute(
                helper,
                base,
                work,
                code,
                output_limit,
                before_spawn=lambda: journal.start(receipt.token, boundary),
                before_start=lambda child: journal.arm(receipt.token, child, boundary),
                checkpoint_limits=(self.config.limits.checkpoint_bytes, self.config.limits.files),
            )

        return self.execute_reserved(client, receipt, code, startup, native, boundary)

    def execute_reserved(
        self,
        client: Client,
        receipt: remote_scratch.Receipt,
        request: bytes,
        startup: Path,
        run: Callable[[Path, Path, bool, NativeJournal], bytes],
        boundary: Callable[[str], None] = lambda _: None,
    ) -> bytes:
        """Restore, supervise and publish under the exact generation and scratch receipt."""
        binding = self._binding(receipt)
        if hashlib.sha256(request).hexdigest() != receipt.request:
            raise Refused("native request differs from receipt")
        if self.owner is not None and not (self.root / "shared.sqlite").is_file():
            raise Refused("generation journal must be provisioned before execution")
        with self._store() as store:
            store.begin(
                receipt.token,
                binding,
                scratch=ScratchLimits(receipt.bytes, receipt.entries, self.scratch.total_bytes),
            )
            boundary("after_local_admission")
            journal = NativeJournal(store)
            work = journal.prepare(receipt.token)
            restored = work / "restored"
            limits = self.config.limits
            previous = client.restore(
                self.session,
                receipt.owner,
                restored,
                checkpoint_bytes=limits.checkpoint_bytes,
                files=limits.files,
            )
            boundary("after_remote_restore")
            result = run(restored if previous else startup, work, previous is not None, journal)
            client.publish(
                self.session,
                receipt.owner,
                receipt.call,
                request,
                work / "candidate",
                result,
                result_bytes=limits.result_bytes,
            )
            boundary("after_remote_publication")
            return result

    def reconcile(
        self,
        receipt: remote_scratch.Receipt,
        boundary: Callable[[str], None] = lambda _: None,
    ) -> bool:
        """Stop the exact helper and remove scratch; missing local evidence refuses release."""
        binding = self._binding(receipt)
        if not (self.root / "shared.sqlite").is_file():
            raise Refused("native scratch journal is unavailable")
        with self._store() as store:
            row = store.db.execute(
                "SELECT request,status FROM calls WHERE session=? AND id=?",
                (self.session, receipt.token),
            ).fetchone()
            if row is None or row["request"] != hashlib.sha256(binding).hexdigest():
                raise Refused("native scratch receipt is not recorded")
            launch = store.db.execute(
                "SELECT identity FROM launches WHERE session=? AND call=?",
                (self.session, receipt.token),
            ).fetchone()
            if launch is not None:
                if launch["identity"] is not None:
                    terminate(Identity.decode(launch["identity"]))
                    boundary("after_helper_termination")
                NativeJournal(store).reclaim(receipt.token, boundary)
            elif row["status"] != "interrupted":
                raise Refused("native cleanup lacks a terminal identity")
            with store._transaction():  # pyright: ignore[reportPrivateUsage]
                audit_root(store)
            return True

    def provision(self) -> None:
        """Provision a private generation root before admitting work; never replace a lost root."""
        if self.owner is None:
            raise Refused("generation ownership is not configured")
        with self._store(provision=True):
            pass

    def verify_provisioned(self) -> None:
        """Open the existing generation journal before admitting a new router call."""
        if self.owner is None:
            raise Refused("generation ownership is not configured")
        with self._store():
            pass

    def fence(self, request: Fence, boundary: Callable[[str], None] = lambda _: None) -> bool:
        """Retire this complete generation before cleanup; a busy or lost journal refuses proof."""
        owner = self.owner
        if (
            owner is None
            or request.scope != "guest"
            or request.resource != owner.resource
            or request.sessions != (self.session,)
        ):
            raise Refused("fence does not cover this generation journal")
        if not (self.root / "shared.sqlite").is_file():
            raise Refused("generation journal is unavailable")
        with self._store() as store:
            NativeJournal(store).delete(boundary)
            with store._transaction():  # pyright: ignore[reportPrivateUsage]
                audit_root(store)
            return True
