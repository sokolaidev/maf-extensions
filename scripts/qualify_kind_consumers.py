"""Qualify existing published images on trusted main without rebuilding or publishing them."""

from __future__ import annotations

import argparse
import importlib.metadata
import os
import platform
import re
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import consumer_qualification as consumer
from container_release import ISSUER, REPOSITORY, ROOT, decode, digest, now, read, write
from container_release_history import GitHub, History
from image_release_needed import release_evidence


def verified_source_commit(root: Path) -> str:
    """Only the dedicated workflow's main checkout can produce authoritative evidence."""
    source = consumer.git(root, "rev-parse", "HEAD")
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("GITHUB_EVENT_NAME") not in {"push", "workflow_dispatch", "workflow_run"}
        or os.environ.get("GITHUB_SHA") != source
        or os.environ.get("GITHUB_WORKFLOW_REF")
        != (f"{REPOSITORY}/{consumer.WORKFLOW}@refs/heads/main")
    ):
        raise ValueError("Consumer evidence requires the trusted main workflow checkout")
    if consumer.git(root, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Consumer evidence requires clean tracked inputs")
    return source


def consumer_revision(root: Path, requested: str = "") -> str:
    """Restrict historical execution to merged commits with the same fingerprint policy."""
    signer = verified_source_commit(root)
    source = requested or signer
    if not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("Consumer source must be a full immutable commit SHA")
    consumer.git(root, "merge-base", "--is-ancestor", source, signer)
    policy = (
        "scripts/consumer_qualification.py",
        "scripts/select_image_security.py",
        "scripts/image_sqlite.py",
        "scripts/container_release.py",
        "scripts/container_release_history.py",
        "scripts/classic_docker_store.py",
        ".github/actions/setup-classic-docker",
    )
    if consumer.git(root, "diff", "--name-only", source, signer, "--", *policy):
        raise ValueError(
            "Historical consumer fingerprint policy differs; prepare a replacement release"
        )
    return source


def checked_consumer(root: Path, checkout: Path, requested: str) -> str:
    """Bind a clean consumer checkout to the revision selected by the trusted workflow."""
    source = consumer_revision(root, requested)
    if consumer.git(checkout, "rev-parse", "HEAD") != source:
        raise ValueError("Consumer checkout differs from the selected source")
    if consumer.git(checkout, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Consumer evidence requires clean tracked inputs")
    return source


def selection(root: Path, before: str, requested: str, source: str = "") -> list[dict[str, str]]:
    """Select affected declared consumers with completed images; dispatch can refresh all."""
    snapshot = History().head()
    rehearsal = requested == "retry-rehearsal"
    if rehearsal:
        selected = {"antivirus", "shell"}
    elif requested == "all":
        selected = set(consumer.BACKENDS)
    elif requested in consumer.BACKENDS:
        selected = {requested}
    else:
        raise ValueError("Unknown requested profile")
    if snapshot is None:
        if rehearsal:
            raise ValueError("Retry rehearsal requires a published image catalogue")
        return []
    source = source or consumer.git(root, "rev-parse", "HEAD")
    result = []
    for package, profiles in consumer.KIND_IMAGES.items():
        for profile in profiles:
            if profile not in selected:
                continue
            name = snapshot.catalogue["current"].get(profile)
            if name is None:
                print(f"{profile}: no published image to requalify")
                continue
            record = snapshot.catalogue["releases"][name]
            for backend in consumer.BACKENDS[profile]:
                if rehearsal and backend != "docker":
                    continue
                expected = consumer.inputs(root, source, package, profile, backend, record)
                if re.fullmatch(r"[0-9a-f]{40}", before) and before != "0" * 40:
                    try:
                        previous = consumer.inputs(root, before, package, profile, backend, record)
                    except (ValueError, KeyError, subprocess.SubprocessError):
                        previous = None
                    if previous == expected:
                        continue
                result.append({"package": package, "profile": profile, "backend": backend})
    if rehearsal and {row["profile"] for row in result} != selected:
        raise ValueError("Retry rehearsal requires both antivirus and shell Docker consumers")
    return result


def historical_runtime(
    checkout: Path, profile: str, image_id: str, evidence: Path, published: dict
) -> dict:
    """Execute the selected checkout's harness in its locked environment without signing access."""
    request = evidence / "consumer-execution-input.json"
    result = evidence / "consumer-execution.json"
    write(request, {"profile": profile, "imageId": image_id, "runtime": published})
    program = """
import importlib.metadata
import platform
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "scripts"))
from check_container_release_image import check
from container_release import read, write
request = read(Path(sys.argv[1]))
runtime = check(request["profile"], request["imageId"], Path(sys.argv[1]).parent,
                published_runtime=request["runtime"])
write(Path(sys.argv[2]), {"runtime": runtime, "python": platform.python_version(),
    "distributions": sorted({(d.metadata["Name"], d.version)
                             for d in importlib.metadata.distributions()})})
"""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "PYTHONPATH",
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
            "ACTIONS_ID_TOKEN_REQUEST_URL",
        }
    }
    subprocess.run(
        ["uv", "run", "--locked", "python", "-c", program, str(request), str(result)],
        cwd=checkout,
        env=environment,
        check=True,
        timeout=2400,
    )
    return read(result)


@contextmanager
def antivirus_updates(profile: str, image_id: str) -> Iterator[None]:
    """Prepare one host snapshot for the current or historical offline harness."""
    variable = "MAF_ANTIVIRUS_UPDATE_DIRECTORY"
    if profile != "antivirus" or os.environ.get(variable):
        yield
        return
    # The directory provider consumes signed CVDs, not locally reconstructed CLDs.
    refresh = """\
cd /opt/maf-antivirus/seed
cat > freshclam.conf <<'EOF'
DatabaseMirror database.clamav.net
DatabaseDirectory /opt/maf-antivirus/seed
DatabaseOwner root
ScriptedUpdates no
Bytecode yes
EOF
freshclam --config-file="$PWD/freshclam.conf"
for db in main daily bytecode; do
    sigtool --info "$db.cvd"
done
"""
    with tempfile.TemporaryDirectory(prefix="consumer-clamav-") as directory:
        name = f"consumer-clamav-{uuid4().hex}"
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--name",
                    name,
                    "--pull=never",
                    "--entrypoint",
                    "sh",
                    image_id,
                    "-ec",
                    refresh,
                ],
                check=True,
                timeout=600,
            )
            subprocess.run(
                ["docker", "cp", f"{name}:/opt/maf-antivirus/seed/.", directory],
                check=True,
                timeout=120,
            )
        finally:
            subprocess.run(["docker", "rm", "-f", name], check=True, timeout=30)
        os.environ[variable] = directory
        try:
            yield
        finally:
            os.environ.pop(variable, None)


def qualify(
    root: Path,
    package: str,
    profile: str,
    backend: str,
    output: Path,
    *,
    checkout: Path | None = None,
    requested: str = "",
) -> None:
    """Authenticate published bytes before executing the profile's existing runtime checks."""
    from check_container_release_image import check
    from check_kind_release_images import qualified
    from container_release_registry import anonymous_pull

    if backend != "docker":
        raise ValueError("No qualification executor for this backend")
    source = verified_source_commit(root)
    checkout = checkout or root
    tested = checked_consumer(root, checkout, requested)
    client = GitHub()
    snapshot = History(client).head()
    if snapshot is None or profile not in snapshot.catalogue["current"]:
        raise ValueError("No completed image is available for consumer qualification")
    record = snapshot.catalogue["releases"][snapshot.catalogue["current"][profile]]
    expected = consumer.inputs(root, tested, package, profile, backend, record)
    evidence = output / "image-release"
    evidence.mkdir(parents=True)
    release_url = release_evidence(client, record, evidence)
    published_runtime = qualified(evidence, record["candidate"])
    image_id = anonymous_pull(record["candidate"])
    with antivirus_updates(profile, image_id):
        if tested == source:
            runtime = check(profile, image_id, evidence, published_runtime=published_runtime)
            distributions = sorted(
                {(d.metadata["Name"], d.version) for d in importlib.metadata.distributions()}
            )
            python = platform.python_version()
        else:
            execution = historical_runtime(checkout, profile, image_id, evidence, published_runtime)
            runtime = execution["runtime"]
            distributions = execution["distributions"]
            python = execution["python"]
    docker = decode(
        subprocess.check_output(
            ["docker", "version", "--format", "{{json .Server}}"], encoding="utf-8", timeout=30
        )
    )
    if docker.get("Os") != "linux" or docker.get("Arch") != "amd64":
        raise ValueError("Consumer qualification requires a Linux/amd64 Docker engine")
    value = {
        "schemaVersion": 1,
        "inputs": expected,
        "sourceCommit": source,
        "consumerCommit": tested,
        "runId": os.environ["GITHUB_RUN_ID"],
        "runAttempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "checkedAt": now(),
        "anonymousPullVerified": True,
        "releaseEvidence": release_url,
        "environment": {
            "python": python,
            "docker": docker,
            "distributions": distributions,
        },
        "runtime": runtime,
    }
    consumer.validate_record(value, expected)
    verified_source_commit(root)
    checked_consumer(root, checkout, requested)
    write(output / consumer.SUBJECT, expected)
    write(output / "consumer-qualification.json", value)


def same_json(left: object, right: object) -> bool:
    """GitHub can render integral floats as integers, but JSON booleans are distinct."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(same_json(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            same_json(a, b) for a, b in zip(left, right, strict=True)
        )
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def retained_attestation(subject: Path, source: str, transfer: dict) -> bool:
    """Match the retained claim under the known signer revision, regardless of result order."""
    result = subprocess.run(
        [
            "gh",
            "attestation",
            "verify",
            str(subject),
            "--repo",
            REPOSITORY,
            "--cert-identity",
            consumer.SIGNER,
            "--cert-oidc-issuer",
            ISSUER,
            "--source-ref",
            "refs/heads/main",
            "--deny-self-hosted-runners",
            "--predicate-type",
            consumer.PREDICATE,
            "--source-digest",
            source,
            "--signer-digest",
            source,
            "--limit",
            "100",
            "--format",
            "json",
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    expected = [
        {"name": consumer.SUBJECT, "digest": {"sha256": digest(subject).removeprefix("sha256:")}}
    ]
    for row in decode(result.stdout):
        statement = row["verificationResult"]["statement"]
        if (
            statement.get("_type") == "https://in-toto.io/Statement/v1"
            and statement.get("predicateType") == consumer.PREDICATE
            and statement.get("subject") == expected
            and same_json(statement.get("predicate"), transfer)
        ):
            return True
    return False


def validate_for_signing(
    root: Path,
    directory: Path,
    package: str,
    profile: str,
    backend: str,
    *,
    requested: str = "",
) -> bool:
    """Return whether this attempt has a fresh, validated transfer to sign."""
    source = verified_source_commit(root)
    tested = consumer_revision(root, requested)
    if os.environ.get("QUALIFY_RESULT") == "failure" and not any(directory.glob("*")):
        print(f"No transfer for {profile}/{backend} after qualification failure")
        return False
    value = read(directory / "consumer-qualification.json")
    subject = read(directory / consumer.SUBJECT)
    expected = consumer.inputs(root, tested, package, profile, backend, subject)
    consumer.validate_record(value, expected)
    if (
        subject != expected
        or value["sourceCommit"] != source
        or value.get("consumerCommit", source) != tested
        or value["runId"] != os.environ["GITHUB_RUN_ID"]
    ):
        raise ValueError("Transferred consumer evidence differs from this workflow attempt")
    # Attestation lookup depends on canonical subject bytes on every platform.
    path = directory / consumer.SUBJECT
    write(path, expected)
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    if value["runAttempt"] != attempt:
        # A failed-jobs rerun can retain successful siblings' transfers.
        if int(value["runAttempt"]) < int(attempt) and retained_attestation(path, source, value):
            print(f"Already attested {profile}/{backend} in attempt {value['runAttempt']}")
            return False
        raise ValueError("Evidence differs from this workflow attempt. Rerun qualification.")
    return True


def main() -> None:
    """Select, execute or validate independent consumer qualification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("select", "qualify", "validate"))
    parser.add_argument("--before", default="")
    parser.add_argument("--package", default="")
    parser.add_argument("--profile", default="all")
    parser.add_argument("--backend", default="docker")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--source", default="")
    parser.add_argument("--consumer-root", type=Path)
    args = parser.parse_args()
    if args.operation == "select":
        import json

        source = consumer_revision(ROOT, args.source)
        matrix = selection(ROOT, args.before, args.profile, source)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"matrix={json.dumps(matrix)}\n")
            output.write(f"source={source}\n")
    else:
        if args.directory is None:
            parser.error("--directory is required")
        if args.operation == "qualify":
            qualify(
                ROOT,
                args.package,
                args.profile,
                args.backend,
                args.directory.resolve(),
                checkout=args.consumer_root.resolve() if args.consumer_root else None,
                requested=args.source,
            )
        else:
            sign = validate_for_signing(
                ROOT,
                args.directory,
                args.package,
                args.profile,
                args.backend,
                requested=args.source,
            )
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                output.write(f"sign={str(sign).lower()}\n")


if __name__ == "__main__":
    main()
