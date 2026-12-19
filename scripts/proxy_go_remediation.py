"""Resolve and verify the shared Go inputs of the Docker and WSLC egress proxy."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from plan_go_remediation import (
    PROXY,
    PROXY_BINARY,
    PROXY_BUILD,
    PROXY_DEPENDENCIES,
    PROXY_MANIFEST,
    PROXY_ROOTS,
    builder_stage,
    locations,
    module_name,
    proxy_modules,
    semver,
)


def resolve(root: Path, requested: dict[str, str]) -> dict[str, bytes]:
    """Reproduce the graph from trusted import anchors without running dependency code."""
    source = (root / PROXY_MANIFEST).parent
    with tempfile.TemporaryDirectory(prefix="proxy-modules-") as directory:
        work = Path(directory)
        for name in PROXY_DEPENDENCIES:
            (work / name).write_bytes((source / name).read_bytes())
        env = {
            key: os.environ[key]
            for key in (
                "PATH",
                "HOME",
                "USERPROFILE",
                "SYSTEMROOT",
                "TEMP",
                "TMP",
                "GOPATH",
                "GOMODCACHE",
                "GOCACHE",
            )
            if key in os.environ
        }
        env.update(
            GOWORK="off", GOTOOLCHAIN="local", GOENV="off", GOPROXY="https://proxy.golang.org"
        )
        for args in (
            [
                "edit",
                *(f"-require={name}@{version}" for name, version in sorted(requested.items())),
            ],
            ["tidy"],
        ):
            subprocess.run(["go", "mod", *args], cwd=work, env=env, check=True, timeout=600)
        return {name: (work / name).read_bytes() for name in ("go.mod", "go.sum")}


def module_files(root: Path, plan: dict[str, Any]) -> dict[str, bytes]:
    """Reject graph changes outside stable upgrades of already declared requirements."""
    requested = {}
    original = (root / PROXY_MANIFEST).read_bytes()
    before = proxy_modules(original)
    for update in plan["updates"]:
        if update["module"] == "stdlib":
            continue
        name = update["module"]
        if (
            update["path"] != PROXY_MANIFEST
            or update["owner"] != PROXY
            or not module_name(name)
            or name not in before
            or before[name] != update["before"]
            or not update["after"].startswith("v")
            or semver(update["after"]) <= semver(before[name])
            or semver(update["after"])[0] != semver(before[name])[0]
        ):
            raise ValueError("Invalid proxy module upgrade")
        requested[name] = update["after"]
    if not requested:
        return {}
    files = resolve(root, requested)
    after = proxy_modules(files["go.mod"])
    if before.keys() != after.keys():
        raise ValueError("Proxy requirements changed outside existing pins")
    expected = original
    for name, version in after.items():
        previous = before[name]
        if version != previous:
            if semver(version)[0] != semver(previous)[0] or semver(version) < semver(previous):
                raise ValueError("Unsafe proxy companion upgrade")
            expected = expected.replace(
                f"\t{name} {previous}".encode(), f"\t{name} {version}".encode()
            )
    if expected != files["go.mod"] or any(
        semver(after[n]) < semver(v) for n, v in requested.items()
    ):
        raise ValueError("Unexpected proxy graph edits or missing fixes")
    return {
        f"{prefix}/dependencies/{name}": raw
        for prefix in PROXY_ROOTS
        for name, raw in files.items()
        if raw != (root / prefix / "dependencies" / name).read_bytes()
    }


def verify_proxy(
    root: Path,
    payload: dict[str, bytes],
    hashes: dict[str, str],
    runtime: dict[str, Any],
    sbom: dict[str, Any],
    plan: dict[str, Any],
) -> None:
    """Bind the controlled Docker consumer and inventory to the exact mirrored inputs."""
    recipe = payload.get(PROXY_BUILD) or (root / PROXY_BUILD).read_bytes()
    compiler = "go" + builder_stage(recipe, "build")[1].decode()
    version = re.search(rb"--branch (v[0-9.]+) ", recipe)
    proxy = runtime["egressProxy"]
    build = proxy["runtime"]
    if (
        runtime["kind"] != "controlled-docker-consumer"
        or proxy["observation"]["proxyImageId"] != runtime["imageId"]
        or proxy["networksRemaining"] != []
        or proxy["containersRemaining"] != []
        or build["goVersion"] != compiler
        or build["dependencyManifests"]
        != {
            f"dependencies/{name}": hashes[f"{PROXY_ROOTS[0]}/dependencies/{name}"]
            for name in PROXY_DEPENDENCIES
        }
    ):
        raise ValueError("Proxy runtime differs from the qualified inputs")
    modules = [
        item
        for item in sbom["artifacts"]
        if item["type"] == "go-module" and PROXY_BINARY in locations(item)
    ]
    main = "github.com/ironsh/iron-proxy"
    mains = [item for item in modules if item["name"] == main]
    if (
        not version
        or len(mains) != 1
        or mains[0]["version"].split("+")[0] != version[1].decode()
        or mains[0]["metadata"]["mainModule"] != main
        or mains[0]["metadata"]["goCompiledVersion"] != compiler
        or {item["version"] for item in modules if item["name"] == "stdlib"} != {compiler}
    ):
        raise ValueError("Unexpected iron-proxy executable or compiler inventory")
    manifest = payload.get(PROXY_MANIFEST) or (root / PROXY_MANIFEST).read_bytes()
    pins = proxy_modules(manifest)
    targets = {update["module"] for update in plan["updates"]} - {"stdlib"}
    if not targets <= pins.keys():
        raise ValueError("Proxy module inventory lacks a target pin")

    # go version -m records the original requirement, Syft the replacement.
    replacements = {
        name: (fork, version)
        for name, old, fork, version in re.findall(
            r"^(?:replace |\t)(\S+)(?: (v\S+))? => (\S+) (v\S+)", manifest.decode(), re.MULTILINE
        )
        if not old or pins.get(name) == old
    }
    inventory: dict[str, set[str]] = {}
    for item in modules:
        inventory.setdefault(item["name"], set()).add(item["version"])
    for name, pin in pins.items():
        binary_name, binary_pin = replacements.get(name, (name, pin))
        # Test-only requirements can be absent from both inventories.
        if (
            name not in targets
            and name not in build["modules"]
            and binary_name not in inventory
            and name not in inventory
        ):
            continue
        if (
            build["modules"].get(name) != pin
            or inventory.get(binary_name) != {binary_pin}
            or (binary_name != name and name in inventory)
        ):
            raise ValueError("Proxy module inventory differs from the proposed pin")
