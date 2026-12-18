"""Build-time downloads with fixed archive checksums; never used at validation time."""

import hashlib
import http.client
import io
import json
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from time import sleep
from typing import Any

_PROVIDER_NAME = r"[a-z0-9][a-z0-9_-]{0,63}"
_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRERELEASE = rf"(?:{_NUMBER}|[0-9]*[a-z-][a-z0-9-]*)"
_VERSION = rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-{_PRERELEASE}(?:\.{_PRERELEASE})*)?"


def engine_go_version(engine: str, recipe: Path | None = None) -> str:
    """Read the engine compiler version from its immutable Dockerfile stage."""
    recipe = recipe or Path(__file__).with_name("Dockerfile")
    matches = re.findall(
        rf"^FROM golang:({_NUMBER}\.{_NUMBER}\.{_NUMBER})-alpine@sha256:[0-9a-f]{{64}}"
        rf" AS {re.escape(engine)}-build\s*$",
        recipe.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if len(matches) != 1:
        raise ValueError(f"Expected one pinned Go stage for {engine}")
    return "go" + matches[0]


def load_json(path: Path) -> Any:
    """Refuse ambiguous image configuration and provider approvals."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)


def load_plan(engine: str, profile: str, config_path: Path | None = None) -> dict[str, Any]:
    """Read engine pins and the selected provider profile before downloading anything."""
    config_path = config_path or Path(__file__).with_name("image.json")
    config = load_json(config_path)
    if (
        type(config["schema"]) is not int
        or config["schema"] != 1
        or config["platform"] != "linux/amd64"
    ):
        raise ValueError("unsupported image build configuration")
    if "base_image" in config:
        raise ValueError("Declare the base image only in Dockerfile")
    if engine not in {"terraform", "opentofu"}:
        raise ValueError("unsupported engine")
    selected = config["engines"][engine]
    if selected["executable"] != ("terraform" if engine == "terraform" else "tofu"):
        raise ValueError("engine executable mismatch")
    if not re.fullmatch(_VERSION, selected["version"], flags=re.IGNORECASE | re.ASCII):
        raise ValueError("engine version must be explicit")
    if not selected["url"].startswith("https://") or not re.fullmatch(
        r"[0-9a-f]{64}", selected["sha256"]
    ):
        raise ValueError("engine archive needs an HTTPS URL and SHA-256")
    if profile not in selected["profiles"]:
        raise ValueError("unsupported provider profile")
    manifest_name = selected["profiles"][profile]
    providers: list[dict[str, Any]] = []
    if manifest_name is not None:
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.json", manifest_name):
            raise ValueError("provider manifest must be a sibling JSON file")
        manifest = load_json(config_path.with_name(manifest_name))
        if type(manifest["schema"]) is not int or manifest["schema"] != 1:
            raise ValueError("unsupported provider manifest schema")
        if manifest["engine"] != engine:
            raise ValueError("provider manifest engine mismatch")
        providers = manifest["providers"]
        identities: set[tuple[str, str, str]] = set()
        for provider in providers:
            if (
                not re.fullmatch(
                    r"[a-z0-9]+(?:[.-][a-z0-9]+)*\.[a-z]{2,63}/"
                    + _PROVIDER_NAME
                    + "/"
                    + _PROVIDER_NAME,
                    provider["source"],
                )
                or not re.fullmatch(_VERSION, provider["version"])
                or provider["platform"] != config["platform"].replace("/", "_")
                or not provider["artifact"]["url"].startswith("https://")
                or not re.fullmatch(r"[0-9a-f]{64}", provider["artifact"]["sha256"])
            ):
                raise ValueError("unsupported provider artifact")
            identity = (provider["source"], provider["version"], provider["platform"])
            if identity in identities:
                raise ValueError("duplicate provider identity")
            identities.add(identity)
    return {
        **selected,
        "platform": config["platform"],
        "providers": providers,
    }


def _download_once(url: str, digest: str) -> bytes:
    """Verify archive identity before extracting or installing it."""
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("archive checksum mismatch")
    return data


def _retryable(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code in {408, 429, 500, 502, 503, 504}
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, socket.gaierror):
        return reason.errno == socket.EAI_AGAIN
    return isinstance(reason, (ConnectionError, TimeoutError, http.client.IncompleteRead))


def download(url: str, digest: str) -> bytes:
    """Retry transient transfers up to twice and verify the complete archive once."""
    attempt = 1
    while True:
        try:
            return _download_once(url, digest)
        except (OSError, http.client.IncompleteRead) as error:
            if attempt == 3 or not _retryable(error):
                raise
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            delay = 2**attempt
            print(
                f"Archive download failed ({error}), retrying ({attempt + 1}/3) in {delay}s",
                file=sys.stderr,
                flush=True,
            )
            sleep(delay)
            attempt += 1


def main(
    engine: str,
    profile: str,
    expected_version: str,
    source_build: str | None = None,
    *,
    config_path: Path | None = None,
    destination: Path = Path("/opt/maf-terraform"),
    bin_directory: Path = Path("/usr/local/bin"),
) -> None:
    """Install inside the image build, refusing labels that disagree with the binary version."""
    plan = load_plan(engine, profile, config_path)
    version, executable = plan["version"], plan["executable"]
    if expected_version != version:
        raise ValueError("image version metadata must match image.json")
    url, digest = plan["url"], plan["sha256"]
    destination.mkdir(parents=True, exist_ok=True)
    notices = destination / "licenses"
    notices.mkdir(exist_ok=True)
    provenance: dict[str, Any]
    if source_build is not None:
        if "source_build" not in plan:
            raise ValueError("source build is not declared for this engine")
        built = Path(source_build)
        record = json.loads((built / "build.json").read_text())
        if record["source"] != plan["source_build"]:
            raise ValueError("source build does not match image.json")
        if set(record["files"]) != {executable, "go.mod", "go.sum", "LICENSE"}:
            raise ValueError("source build inventory is incomplete")
        for name, expected in record["files"].items():
            if hashlib.sha256((built / name).read_bytes()).hexdigest() != expected:
                raise ValueError("source build file checksum mismatch")
        if record.get("go_version", "").split() != [
            "go",
            "version",
            engine_go_version(engine, (config_path or Path(__file__)).with_name("Dockerfile")),
            "linux/amd64",
        ]:
            raise ValueError("source build toolchain mismatch")
        binary = (built / executable).read_bytes()
        (notices / "LICENSE").write_bytes((built / "LICENSE").read_bytes())
        provenance = {"source_build": record}
    else:
        if "source_build" in plan:
            raise ValueError("declared source build is required")
        archive = download(url, digest)
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            binary = bundle.read(executable)
            for entry in bundle.namelist():
                if any(word in entry.upper() for word in ("LICENSE", "NOTICE", "COPYING")):
                    (notices / Path(entry).name).write_bytes(bundle.read(entry))
        provenance = {"archive_sha256": digest}
    path = bin_directory / executable
    path.write_bytes(binary)
    path.chmod(0o755)
    reported = subprocess.run(
        [str(path), "version", "-json"],
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "CHECKPOINT_DISABLE": "1"},
        capture_output=True,
        check=True,
        timeout=30,
    )
    if json.loads(reported.stdout)["terraform_version"] != version:
        raise ValueError("downloaded binary version does not match image.json")
    (destination / "engine.json").write_text(
        json.dumps(
            {
                "engine": engine,
                "version": version,
                "executable": executable,
                "platform": plan["platform"],
                **provenance,
                "binary_sha256": hashlib.sha256(binary).hexdigest(),
                "profile": profile,
            }
        )
    )
    mirror = destination / "mirror"
    mirror.mkdir(exist_ok=True)
    for provider in plan["providers"]:
        package = mirror / provider["source"]
        package.mkdir(parents=True, exist_ok=True)
        name = provider["source"].split("/")[-1]
        filename = f"terraform-provider-{name}_{provider['version']}_{provider['platform']}.zip"
        (package / filename).write_bytes(
            download(provider["artifact"]["url"], provider["artifact"]["sha256"])
        )
    (destination / "terraform.rc").write_text(
        "disable_checkpoint = true\nprovider_installation {\n"
        '  filesystem_mirror { path = "/opt/maf-terraform/mirror" }\n}\n'
        # Registry modules resolve only through records the launcher writes from baked trees.
        'host "registry.terraform.io" {\n  services = {}\n}\n'
        'host "registry.opentofu.org" {\n  services = {}\n}\n'
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
