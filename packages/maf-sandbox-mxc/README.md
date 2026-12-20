# maf-sandbox-mxc

[![PyPI](https://img.shields.io/pypi/v/maf-sandbox-mxc)](https://pypi.org/project/maf-sandbox-mxc/) [![Python](https://img.shields.io/pypi/pyversions/maf-sandbox-mxc)](https://pypi.org/project/maf-sandbox-mxc/) [![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE)

> **Experimental.** The API may change without notice. Importing the package emits `MafSandboxMxcExperimentalWarning`.

Durable MXC Python sessions, bounded helper transports and mutual-TLS coordination. `MxcSandboxBackend` supplies a closed-network native Python program channel with bounded input and output files. The initial adapter/CodeAct workloads passed independently on Linux/KVM and Windows/WHP in [run 44001109808](https://github.com/sokolaidev/maf-extensions/actions/runs/44001109808); this records the initial retained file profile. Review changes to recovery and program errors require a new native run; MXC 1.1 console qualification and production acceptance remain separate.

## Runtime surfaces

- `shared_store`, `native_journal` and `shared_call` provide SQLite publication, checkpoint recovery, result replay, quotas, freshness and cleanup ownership.
- `remote_authority`, `remote_api`, `remote_host` and `remote_control` provide fenced ownership and mutually authenticated checkpoint transfer between configured hosts.
- `files` and `streams` provide bounded transport for the separately qualified custom-kernel profiles.
- `host_call` supervises the pinned native helper with bounded output. The legacy single-owner CLI and crash probes remain in repository tooling.

The adapter depends on `maf-sandbox`; the underlying journal and transports use the Python standard library. Installing the Python wheel leaves the host runtime untouched. The first `prepare` call with host storage provisions the local runtime. Hosts can also supply explicit asset identities. Existing stores retain their original helper/profile bindings; packaging does not migrate checkpoints or change wire/store formats.

## Prepare a local backend

The [local CodeAct sample](https://github.com/sokolaidev/maf-extensions/tree/3a3ebf1860bef1f100c574ee39d833811248e8ca/samples/experimental/local_mxc_codeact) asks an LLM to generate a pandas program, runs it on this backend and verifies its stdout. It includes first-run instructions for Linux and Windows.

On x86-64 Linux, the service account needs read/write access to `/dev/kvm`. On x64 Windows, enable Windows Hypervisor Platform. Use a private local filesystem with room for the archive, expanded rootfs, startup and checkpoint data. Use the same service account and root across restarts. A container running the host component also needs the hypervisor device and a persistent private volume to recover after container replacement.

```python
from pathlib import Path

from maf_sandbox import SandboxRouter
from maf_sandbox_mxc import LocalMxcWorkspaces, MxcSandboxBackend

# Paths come from the host application’s configuration.
state = Path(host_config.mxc_state_directory)
workspaces = LocalMxcWorkspaces(Path(host_config.mxc_temporary_directory))
backend = await MxcSandboxBackend.prepare(root=state, workspaces=workspaces)
try:
    router = SandboxRouter([backend])
    # Pass the router to the application's sandbox tools.
finally:
    await backend.aclose()
```

The host supplies an absolute durable root and an implementation of the `MxcWorkspaces` port. The backend selects the platform bundle, verifies the archive, helper and initrd, builds a pristine startup snapshot locally, and creates the SQLite journal before returning. Both fresh and persistent execution use SQLite for ownership, accounting and retry identities. No database server is required. Fresh mode starts guest Python from the baseline. For recoverable Python state, pass `persistent=True` to `prepare` with `SandboxRouter([backend], min_cleanup=Cleanup.RECLAIM)`. The modes have separate installation directories. A second owner is refused. Reopening verifies the assets and existing store without downloading or initializing again. Missing, corrupt or incompatible state needs explicit operator recovery.

For offline setup pass `bundle=Path("/path/to/mxc-linux-x86_64.zip")` or the Windows equivalent. Until the v2 runtime release is published, use the [candidate build](https://github.com/sokolaidev/maf-extensions/actions/runs/50549161338) this way. Online setup requires the pinned v2 archive. Offline setup also accepts a saved v1 archive with its original helper. Both versions use the same pinned initrd and closed-network file profile. Existing journals retain their exact helper and startup identities. Use a separate root to try a different helper.

The host supplies the same dependencies for online and offline setup. The installation belongs to one host and one security principal. Remote coordination remains an explicit configuration. The provider leases private empty directories for installation, the bootstrap process home, and coordinator transfer staging. Installation and transfer staging must share a filesystem with their publication destination so a rename is atomic. The provider owns lease cleanup on success, failure and cancellation, and its host can collect abandoned leases after process loss. For native calls the provider reserves the journal-recorded `journal/scratch/<token>` address and releases its audited contents after the helper exits. This stable address lets a new process verify ownership and resume interrupted cleanup. A time-based temporary-directory sweep must exclude these reservations. Retained journals live in `fresh/journal` and `persistent/journal`.

### Sandbox protocol and data exposure

| Boundary | Behavior |
| --- | --- |
| Admission | The factory returns the existing `MxcSandboxBackend`. Its microVM, exclusive call admission, closed egress, program channel and bounded file declarations apply through the router. Requests for a shell, host tools, an arbitrary image or outbound guest networking are refused. |
| Supply chain | First online setup makes an anonymous host HTTPS request to a fixed GitHub Release and permits redirects to specific GitHub asset hosts. GitHub sees the host IP and requested platform. Offline setup and cache reuse work without that request. The package pins the archive, executable with embedded kernel, and upstream initrd. These checks trust the wheel distributor, release build and native code. |
| Host/guest boundary | The native bootstrap handles trusted runtime inputs only. It starts with a private temporary home, a restricted environment and no inherited application output streams. Distributed bundles contain only the helper and pristine rootfs. Guest programs, session checkpoints and SQLite data stay out of distribution artifacts. |
| Storage and leakage | Checkpoints can contain Python variables, secrets and file contents. Retained results can contain stdout, stderr and collected files, including unremoved input files. The injected provider runs with the host’s filesystem privileges and can read these bytes. Treat its workspace root, the durable root, backups, application logs and delivered artifacts as sensitive. SQLite and the checkpoint files use filesystem access controls and have no application-layer encryption. Use encrypted local storage where required. |
| Tenant and lifecycle boundaries | Use separate host accounts and private roots for mutually untrusted applications. Protect ancestor directories from replacement. A privileged administrator or code running as the same account can read or change the store. `aclose()` releases ownership. Disposal and scope purge follow the existing replay/retention policy. Intentional destruction requires stopping owners and removing retained roots and backups. |

The default quotas are 32 GiB per session and 64 GiB per journal, with a 32 MiB retained result envelope. These are admission ceilings. Free disk space, host security, backup retention and recovery from machine loss remain deployment responsibilities.

### Native bundle qualification and distribution

Run **Build MXC native setup bundles** to build both platform archives from the pinned file-profile recipe. It uses the qualified upstream source, bounded-file kernel and verified rootfs. The exact candidates pinned here came from [build 50549161338](https://github.com/sokolaidev/maf-extensions/actions/runs/50549161338). Use the same workflow with the build run ID to test the installed wheel and both candidate archives on KVM and WHP. It verifies checksums through the consumer factory. Independently rebuilt executables or ZIP metadata may have different digests.

To publish the native ZIPs, open **Actions → Build MXC native setup bundles → Run workflow** on `main` and select **Promote**. Leave **bundle_run** empty for the pinned v2 build, or enter another eligible build run ID. Review the build provenance and third-party redistribution notices. After Linux/KVM and Windows/WHP qualification passes, approve the `container-release` deployment in Actions. The workflow verifies the original ZIPs against the backend pins, publishes both on the immutable `mxc-runtime-files-v2` release, and checks their public download URLs using the backend’s anonymous client. Rerunning the same candidate resumes a matching draft or verifies an already published release. A build artifact is available only for its GitHub Actions retention period. Future profile upgrades require new pins, a versioned release and a separate compatibility decision for existing journals.

## Explicit native configuration

Construct `MxcSandboxConfig` with the host-owned helper, startup directory, private journal root, a runtime profile name, expected helper SHA-256, `startup_identity(startup)`, `Limits` and `ScratchLimits`. Pin identities from qualification evidence rather than accepting assets from an untrusted request. Keep the configured assets immutable while the backend is open. Call `await backend.initialize()` once for a new root; subsequent backend instances reopen that journal on acquisition and refuse a missing or mismatched store. `await backend.aclose()` releases ownership while retaining checkpoints and completed results. Disposal retires the selected session and collects checkpoint payloads while preserving retained results and permanent retry identities. Key disposal and scope purge retry retired epochs that still own native resources, including epochs not acquired by this process. Acquisition visits a bounded batch of retired epochs for checkpoint collection and due result expiry; execution also maintains the active session.

The result allowance must cover base64-encoded artifacts and both streams. For the default transfer envelope, the native qualification uses `Limits(..., result_bytes=32 * 1024**2)`. Scratch admission must also cover two configured maximum checkpoints plus bounded input, output and metadata staging; the transport refuses insufficient budgets before starting a guest.

The first channel uses the retained MXC 1.0.1 file-capable custom profile with the directory-collection helper extension. The MXC 1.1 console profile is a separate qualification and cannot supply this file/independent-stream contract. Allowlisted and unrestricted network requests, guest images, shell execution and host tools are refused. Use `ProgramRequirements(max_program_bytes=65536)` and a call timeout of at most 90 seconds. Configure CodeAct file transfer limits within the default 16 MiB / 64-file envelope. Stage uploads beneath their allocated call directory, such as `call-id/input.csv` relative to `/workspace/calls`; root-level uploads are refused because no native call owns them. Directory collection includes input files still present after execution, so they count toward the output envelope. Output exceeding either independent one-MiB stream allowance refuses publication rather than returning an apparently complete `ExecResult`.

Fresh interpreter state is the default. Set `persistent=True` and explicitly select router `Cleanup.RECLAIM` to retain Python state across successful calls and router restarts. Recovery binds the exact stored contract and remains distinct from a fresh baseline; RESET and DISPOSE never authorize it. Persistent recovery requires core 0.55 or the repository workspace containing that prepared release; core 0.54 supports fresh mode and refuses persistent configuration before allocating backend resources. The router's normal disposal policy remains appropriate for fresh calls. Every successful native call collects its bounded directory, reclaims native call files and commits the checkpoint with its result before acknowledgment. Collected files are immutable host-side snapshots for delivery; they are not paths into the host filesystem. The backend rejects concurrent direct access outside its `call_admission` scope and waits for native shutdown on cancellation.

Guest-language failures return bounded stdout, stderr and a nonzero exit status, including the traceback. They release scratch without publishing a checkpoint or successful retry result; the next call restores the last successful state. Native transport failures still refuse the call.

Direct `run_call` users supply a stable call ID and the exact original request when retrying after recovery. `replay_result` retrieves the full retained result envelope using the original instance ID, call ID and `files.request.Request`, including after disposal and without native assets; it requires matching call admission. An unknown, interrupted or expired identity is refused rather than executed again. Collected output snapshots become new inputs only after an explicit host upload. CodeAct allocates a new call directory for each new tool call; issuing a new tool call does not automatically replay an earlier one. The existing coordinator and freshness-witness APIs remain separate from this local adapter. Whole-machine recovery, allowlist enforcement and production qualification remain outside this candidate.

## Development and qualification

Install from this directory with `pip install .`, or use the repository's uv workspace. Build and qualification tooling remains under `scripts/experiments`, importing this package. Generated reports belong outside Git and hosted reports remain workflow artifacts subject to retention.

MXC 1.1 rich-state qualification is recorded separately from the 1.0.1 custom file/stream profiles. A package build or offline test pass does not establish native isolation, cross-platform checkpoint portability, physical power-loss recovery or production readiness. Networking remains closed for the qualified Hyperlight profile.

The [MXC research record](https://github.com/sokolaidev/maf-extensions/blob/main/docs/sandbox/research/mxc-backend.md) contains the accepted design, implementation status, native evidence, reproduction instructions and workflow entry points.

### Compatible-machine file recovery

A host can bind one persistent router key and execution contract to an independently provisioned coordinator session. Local SQLite remains the default. Build the coordinator's `Session` with `MxcCoordinatorBinding.session(config, key, spec, compatibility)`. The deployment supplies the verified OS, architecture and CPU compatibility profile, a mutual-TLS client and the worker's host/boot certificate grant. Include `status` and, for disposal, `retire` in its operation grant. Acquire the owner with `expected_profile=session.digest` and provision its generation-bound `remote_host.Host` journal before the first call. For a restart, reopen the existing journal. The configured root and scratch limits must match the host.

Construct `MxcSandboxBackend(config, coordinator=MxcCoordinatorBinding(client, host, key, spec, compatibility))` and register it with the router. The binding admits only that key, spec and session epoch. Session status and result replay go to the coordinator. Successful execution publishes the verified file result and checkpoint before acknowledgment. The trusted controller must reconcile the execution receipt before another new call, reclaim or retirement. Closing the backend releases its local handles. Retiring a session refuses new calls and preserves retained retries until expiry. Provision a new session epoch for subsequent execution.

Select `file_router` in the [cross-runner workflow](https://github.com/sokolaidev/maf-extensions/actions/workflows/mxc-cross-runner.yml) to exercise acknowledgment loss on A, controller-confirmed fencing, exact file replay on a compatible B, and the next stateful call through the router.
