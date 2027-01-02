"""Manifest-driven engine installation and image version metadata."""

import ast
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import urllib.error
import uuid
import zipfile
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

IMAGE_SOURCE = Path(__file__).resolve().parents[1] / "images/terraform-sandbox"
sys.path.insert(0, str(IMAGE_SOURCE))
sys.path.insert(0, str(IMAGE_SOURCE.parents[1] / "scripts"))
import build_image  # noqa: E402
import install  # noqa: E402
import terraform_dependencies as prep  # noqa: E402


@pytest.fixture
def config_path(tmp_path):
    for name in ("image.json", "dependencies.terraform.json", "dependencies.opentofu.json"):
        (tmp_path / name).write_bytes((IMAGE_SOURCE / name).read_bytes())
    config = tmp_path / "image.json"
    document = json.loads(config.read_text())
    for engine in document["engines"].values():
        engine.pop("source_build", None)
    config.write_text(json.dumps(document))
    return tmp_path / "image.json"


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_profiles_reuse_approved_provider_manifests(engine):
    empty = install.load_plan(engine, "builtin")
    assert empty["providers"] == []
    approved = json.loads((IMAGE_SOURCE / f"dependencies.{engine}.json").read_text())
    mirrored = install.load_plan(engine, "random")
    assert mirrored["providers"] == approved["providers"]


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_live_random_fixture_matches_the_image_mirrors(engine):
    fixture = "packages/maf-sandbox-terraform/tests/test_terraform_docker.py"
    providers = install.load_plan(engine, "random")["providers"]
    versions = {p["version"] for p in providers if p["source"].endswith("/hashicorp/random")}
    tree = ast.parse((IMAGE_SOURCE.parents[1] / fixture).read_text(encoding="utf-8"))
    configurations = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and 'source = "hashicorp/random"' in node.value
    ]
    assert configurations
    for configuration in configurations:
        match = re.search(r'version\s*=\s*"([^"]+)"', configuration)
        assert match is not None
        assert match[1] in versions


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize(
    "source", ["example.com/foo_bar/random", "example.com/hashicorp/random_type"]
)
def test_provider_source_uses_preparation_manifest_grammar(config_path, engine, source):
    path = config_path.with_name(f"dependencies.{engine}.json")
    manifest = json.loads(path.read_text())
    manifest["providers"][0]["source"] = source
    path.write_text(json.dumps(manifest))
    assert install.load_plan(engine, "random", config_path)["providers"][0]["source"] == source


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("version", ["3.7.2-rc1", "3.7.2-beta.2"])
def test_provider_prerelease_uses_preparation_manifest_grammar(config_path, engine, version):
    path = config_path.with_name(f"dependencies.{engine}.json")
    manifest = json.loads(path.read_text())
    manifest["providers"][0]["version"] = version
    path.write_text(json.dumps(manifest))
    assert install.load_plan(engine, "random", config_path)["providers"][0]["version"] == version
    assert prep.checked_manifest(manifest)["providers"][0]["version"] == version


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("target", ["image", "provider"])
@pytest.mark.parametrize("schema", [True, 1.0])
def test_schema_requires_integer_one_before_download(
    config_path, monkeypatch, engine, target, schema
):
    path = (
        config_path if target == "image" else config_path.with_name(f"dependencies.{engine}.json")
    )
    document = json.loads(path.read_text())
    document["schema"] = schema
    path.write_text(json.dumps(document))
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    version = install.load_plan(engine, "builtin")["version"]
    with pytest.raises(ValueError):
        install.main(
            engine,
            "random",
            version,
            config_path=config_path,
            destination=config_path.parent / "output",
        )


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("changed_digest", [False, True])
def test_repeated_provider_identity_refused_before_download(
    config_path, monkeypatch, engine, changed_digest
):
    path = config_path.with_name(f"dependencies.{engine}.json")
    manifest = json.loads(path.read_text())
    repeated = json.loads(json.dumps(manifest["providers"][0]))
    if changed_digest:
        repeated["artifact"]["sha256"] = "0" * 64
    manifest["providers"].append(repeated)
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    version = json.loads(config_path.read_text())["engines"][engine]["version"]
    with pytest.raises(ValueError, match="duplicate provider identity"):
        install.main(
            engine,
            "random",
            version,
            config_path=config_path,
            destination=config_path.parent / "output",
        )


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("target", ["image", "provider", "artifact"])
def test_ambiguous_image_inputs_refused_before_download(config_path, monkeypatch, engine, target):
    if target == "image":
        text = config_path.read_text()
        config_path.write_text('{"engines":{},' + text.lstrip()[1:])
    else:
        path = config_path.with_name(f"dependencies.{engine}.json")
        text = path.read_text()
        if target == "provider":
            text = '{"providers":[],' + text.lstrip()[1:]
        else:
            text = text.replace('"artifact": {', '"artifact": {"sha256":"' + "0" * 64 + '",', 1)
        path.write_text(text)
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    version = install.load_plan(engine, "builtin")["version"]
    with pytest.raises(ValueError, match="duplicate JSON key"):
        install.main(
            engine,
            "random",
            version,
            config_path=config_path,
            destination=config_path.parent / "output",
        )


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_build_includes_configured_provider_manifest(config_path, monkeypatch, engine):
    config = json.loads(config_path.read_text())
    config["engines"][engine]["profiles"]["custom"] = "approved.custom.json"
    config_path.write_text(json.dumps(config))
    config_path.with_name("approved.custom.json").write_bytes(
        (IMAGE_SOURCE / f"dependencies.{engine}.json").read_bytes()
    )
    monkeypatch.setattr(build_image, "__file__", str(config_path.with_name("build_image.py")))
    command = build_image.build_command(engine, "custom")
    assert "PROVIDER_MANIFEST=approved.custom.json" in command
    assert "PROVIDER_MANIFEST=image.json" in build_image.build_command(engine, "builtin")


def stage_custom_image(tmp_path, engine):
    context = tmp_path / "images/terraform-sandbox"
    context.mkdir(parents=True)
    for name in (
        "Dockerfile",
        "build_image.py",
        "build_go.py",
        "build_opentofu.py",
        "build_terraform.py",
        "install.py",
        "runner.py",
        "image.json",
    ):
        shutil.copyfile(IMAGE_SOURCE / name, context / name)
    recipe = context.parent / "wolfi-runtime"
    recipe.mkdir()
    for name in ("APKBUILD", "package.sh"):
        shutil.copyfile(IMAGE_SOURCE.parent / "wolfi-runtime" / name, recipe / name)
    manifest_name = "approved.custom.json"
    shutil.copyfile(IMAGE_SOURCE / f"dependencies.{engine}.json", context / manifest_name)
    config_path = context / "image.json"
    config = json.loads(config_path.read_text())
    config["engines"][engine]["profiles"]["custom"] = manifest_name
    config_path.write_text(json.dumps(config))
    return context


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_staged_custom_image_builder_loads_without_checkout_imports(tmp_path, engine, monkeypatch):
    context = stage_custom_image(tmp_path, engine)
    monkeypatch.setattr(build_image, "__file__", str(context / "build_image.py"))
    command = build_image.build_command(engine, "custom")
    recipe = context.parent / "wolfi-runtime"
    assert command[command.index("--build-context") + 1] == f"wolfi-packaging={recipe}"
    for name in ("APKBUILD", "package.sh"):
        assert (recipe / name).read_bytes() == (
            IMAGE_SOURCE.parent / "wolfi-runtime" / name
        ).read_bytes()
    loaded = subprocess.run(
        [sys.executable, "-E", str(context / "build_image.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert loaded.returncode == 0, loaded.stdout + loaded.stderr
    assert "--profile" in loaded.stdout


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_live_build_with_custom_provider_manifest(tmp_path, engine):
    if os.environ.get("MAF_IMAGE_BUILD_TESTS") != "1":
        pytest.skip("needs explicit Docker image build opt-in")
    context = stage_custom_image(tmp_path, engine)
    tag = "maf-image-config-test:" + uuid.uuid4().hex
    try:
        built = subprocess.run(
            [
                sys.executable,
                str(context / "build_image.py"),
                "--engine",
                engine,
                "--profile",
                "custom",
                "--tag",
                tag,
            ],
            capture_output=True,
            text=True,
            timeout=3600,
        )
        assert built.returncode == 0, built.stdout + built.stderr
        inspection_script = (
            "import json,pathlib; p=pathlib.Path('/opt/maf-terraform'); "
            "assert json.loads((p/'engine.json').read_text())['profile']=='custom'; "
            "assert len(list((p/'mirror').rglob('*.zip')))==1"
        )
        inspected = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                tag,
                "/usr/local/bin/python3",
                "-I",
                "-c",
                inspection_script,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert inspected.returncode == 0, inspected.stdout + inspected.stderr
    finally:
        subprocess.run(["docker", "image", "rm", tag], capture_output=True, timeout=30)


@pytest.fixture
def transfer(monkeypatch):
    fetch, sleep = Mock(), Mock()
    monkeypatch.setattr(install.urllib.request, "urlopen", fetch)
    monkeypatch.setattr(install, "sleep", sleep)
    return fetch, sleep


def test_download_retries_refusal_and_incomplete_read_from_scratch(transfer):
    fetch, sleep = transfer
    url = "https://example.com/provider.zip"
    partial = MagicMock()
    partial.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"part")
    fetch.side_effect = [
        urllib.error.URLError(ConnectionRefusedError()),
        partial,
        io.BytesIO(b"archive"),
    ]

    assert install.download(url, hashlib.sha256(b"archive").hexdigest()) == b"archive"
    assert fetch.call_args_list == [call(url, timeout=120)] * 3
    assert sleep.call_args_list == [call(2), call(4)]
    partial.__exit__.assert_called_once()


def test_download_raises_last_error_after_three_attempts(transfer):
    fetch, sleep = transfer
    url = "https://example.com/provider.zip"
    last = TimeoutError("timed out")
    fetch.side_effect = [
        urllib.error.HTTPError(url, 429, "busy", Message(), None),
        urllib.error.HTTPError(url, 503, "unavailable", Message(), None),
        last,
    ]

    with pytest.raises(TimeoutError) as raised:
        install.download(url, "0" * 64)
    assert raised.value is last
    assert fetch.call_count == 3
    assert sleep.call_args_list == [call(2), call(4)]


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.HTTPError("https://example.com", 404, "missing", Message(), None),
        urllib.error.URLError(ssl.SSLCertVerificationError()),
        io.BytesIO(b"wrong archive"),
    ],
)
def test_download_never_retries_permanent_failures(transfer, failure):
    fetch, sleep = transfer
    fetch.side_effect = [failure]

    expected = type(failure) if isinstance(failure, Exception) else ValueError
    with pytest.raises(expected):
        install.download("https://example.com/provider.zip", "0" * 64)
    fetch.assert_called_once()
    sleep.assert_not_called()


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_changed_json_pin_drives_download_metadata_and_build_tag(
    config_path, tmp_path, monkeypatch, engine
):
    config = json.loads(config_path.read_text())
    selected = config["engines"][engine]
    selected["version"] = "9.8.7"
    selected["url"] = f"https://example.com/{engine}/9.8.7/engine.zip"
    binary = b"test binary bytes, never executed on the host"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(selected["executable"], binary)
        archive.writestr("LICENSE.txt", "test license")
    payload = output.getvalue()
    selected["sha256"] = hashlib.sha256(payload).hexdigest()
    config_path.write_text(json.dumps(config))
    downloads = []
    executions = []

    def download(url, digest):
        downloads.append((url, digest))
        return payload

    def report_version(command, **kwargs):
        executions.append(command)
        assert kwargs["env"]["CHECKPOINT_DISABLE"] == "1"
        assert "TF_CLI_ARGS" not in kwargs["env"]
        return SimpleNamespace(stdout=b'{"terraform_version":"9.8.7"}')

    monkeypatch.setattr(install, "download", download)
    monkeypatch.setattr(install.subprocess, "run", report_version)
    destination, binaries = tmp_path / "image", tmp_path / "bin"
    binaries.mkdir()
    install.main(
        engine,
        "builtin",
        "9.8.7",
        config_path=config_path,
        destination=destination,
        bin_directory=binaries,
    )
    assert downloads == [(selected["url"], selected["sha256"])]
    assert executions == [[str(binaries / selected["executable"]), "version", "-json"]]
    metadata = json.loads((destination / "engine.json").read_text())
    assert metadata == {
        "engine": engine,
        "version": "9.8.7",
        "executable": selected["executable"],
        "platform": "linux/amd64",
        "archive_sha256": selected["sha256"],
        "binary_sha256": hashlib.sha256(binary).hexdigest(),
        "profile": "builtin",
    }
    monkeypatch.setattr(
        build_image,
        "load_plan",
        lambda engine, profile, _: install.load_plan(engine, profile, config_path),
    )
    command = build_image.build_command(engine, "builtin")
    assert "ENGINE_VERSION=9.8.7" in command
    assert command[command.index("--tag") + 1] == f"maf-{engine}:9.8.7-builtin"
    assert not any(value.startswith("BASE_IMAGE=") for value in command)
    overridden = build_image.build_command(engine, "builtin", "custom:ci")
    assert "ENGINE_VERSION=9.8.7" in overridden and "custom:ci" in overridden


def test_mismatched_label_version_refuses_before_download(config_path, monkeypatch):
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    with pytest.raises(ValueError, match="metadata must match"):
        install.main("terraform", "builtin", "wrong", config_path=config_path)


def test_actual_binary_version_must_match_manifest(config_path, tmp_path, monkeypatch):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("terraform", b"fake")
    monkeypatch.setattr(install, "download", lambda *a: payload.getvalue())
    monkeypatch.setattr(
        install.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=b'{"terraform_version":"0.0.1"}'),
    )
    binaries = tmp_path / "bin"
    binaries.mkdir()
    version = install.load_plan("terraform", "builtin", config_path)["version"]
    with pytest.raises(ValueError, match="downloaded binary version"):
        install.main(
            "terraform",
            "builtin",
            version,
            config_path=config_path,
            destination=tmp_path / "image",
            bin_directory=binaries,
        )
    assert not (tmp_path / "image/engine.json").exists()


@pytest.mark.parametrize("change", ["base", "platform", "executable", "digest", "profile-path"])
def test_invalid_build_configuration_is_refused(config_path, change):
    config = json.loads(config_path.read_text())
    engine = config["engines"]["terraform"]
    if change == "base":
        config["base_image"] = "python:latest"
    elif change == "platform":
        config["platform"] = "linux/arm64"
    elif change == "executable":
        engine["executable"] = "../../other"
    elif change == "digest":
        engine["sha256"] = "missing"
    else:
        engine["profiles"]["builtin"] = "../other.json"
    config_path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        install.load_plan("terraform", "builtin", config_path)


def test_wrong_engine_provider_profile_is_refused(config_path):
    config = json.loads(config_path.read_text())
    config["engines"]["terraform"]["profiles"]["random"] = "dependencies.opentofu.json"
    config_path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="manifest engine mismatch"):
        install.load_plan("terraform", "random", config_path)


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_live_image_labels_match_installed_binary_and_runtime_metadata(engine):
    image = os.environ.get(f"MAF_{engine.upper()}_E2E_IMAGE")
    if not image:
        pytest.skip("needs explicit real engine image")
    inspected = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    labels = json.loads(inspected.stdout)[0]["Config"]["Labels"]
    script = (
        "import json,pathlib,subprocess; "
        "p=pathlib.Path('/opt/maf-terraform'); m=json.loads((p/'engine.json').read_text()); "
        "r=subprocess.run(['/usr/local/bin/'+m['executable'],'version','-json'],capture_output=True,check=True); "
        "assert json.loads(r.stdout)['terraform_version']==m['version']; print(json.dumps(m))"
    )
    checked = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            image,
            "/usr/local/bin/python3",
            "-I",
            "-c",
            script,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    metadata = json.loads(checked.stdout)
    assert labels["ai.sokol.maf.engine"] == metadata["engine"] == engine
    assert labels["ai.sokol.maf.engine.version"] == metadata["version"]
    assert labels["org.opencontainers.image.version"] == metadata["version"]
    assert metadata["platform"] == "linux/amd64"


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize(
    "version", ["3.7.2-", "3.7.2-.rc", "3.7.2-rc.", "3.7.2-rc..1", "3.7.2-RC1"]
)
def test_provider_invalid_prerelease_refuses_before_download(
    config_path, monkeypatch, engine, version
):
    path = config_path.with_name(f"dependencies.{engine}.json")
    policy = json.loads(path.read_text())
    policy["providers"][0]["version"] = version
    path.write_text(json.dumps(policy))
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    with pytest.raises(ValueError):
        install.main(
            engine,
            "random",
            install.load_plan(engine, "builtin")["version"],
            config_path=config_path,
        )
    with pytest.raises(prep.Refused, match="provider-version"):
        prep.checked_manifest(policy)


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("version", ["1.16.2-.rc", "1.16.2-rc.", "1.16.2-rc..1"])
def test_engine_refuses_empty_prerelease_components(config_path, monkeypatch, engine, version):
    config = json.loads(config_path.read_text())
    config["engines"][engine]["version"] = version
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    with pytest.raises(ValueError, match="engine version"):
        install.main(engine, "builtin", version, config_path=config_path)


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("version", ["1.16.2-rc1", "1.16.2-RC.1"])
def test_engine_accepts_nonempty_prerelease_identifiers(config_path, engine, version):
    config = json.loads(config_path.read_text())
    config["engines"][engine]["version"] = version
    config_path.write_text(json.dumps(config))
    assert install.load_plan(engine, "builtin", config_path)["version"] == version


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize("target", ["engine", "provider"])
@pytest.mark.parametrize("version", ["03.7.2", "3.07.2", "3.7.02", "3.7.2-01", "3.7.2-rc.01"])
def test_numeric_version_components_refuse_leading_zeroes(
    config_path, monkeypatch, engine, target, version
):
    path = (
        config_path if target == "engine" else config_path.with_name(f"dependencies.{engine}.json")
    )
    document = json.loads(path.read_text())
    record = document["engines"][engine] if target == "engine" else document["providers"][0]
    record["version"] = version
    path.write_text(json.dumps(document))
    monkeypatch.setattr(install, "download", lambda *a: pytest.fail("download must not start"))
    with pytest.raises(ValueError):
        install.main(
            engine,
            "builtin" if target == "engine" else "random",
            version if target == "engine" else install.load_plan(engine, "builtin")["version"],
            config_path=config_path,
        )
    if target == "provider":
        with pytest.raises(prep.Refused, match="provider-version"):
            prep.checked_manifest(document)


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
@pytest.mark.parametrize(
    "version", ["0.0.0", "3.7.2-0", "3.7.2-rc.0", "3.7.2-01a", "3.7.2-01-", "3.7.2--"]
)
def test_version_numeric_and_nonnumeric_positive_controls(config_path, engine, version):
    config = json.loads(config_path.read_text())
    config["engines"][engine]["version"] = version
    config_path.write_text(json.dumps(config))
    path = config_path.with_name(f"dependencies.{engine}.json")
    policy = json.loads(path.read_text())
    policy["providers"][0]["version"] = version
    path.write_text(json.dumps(policy))
    assert install.load_plan(engine, "random", config_path)["version"] == version
    assert prep.checked_manifest(policy)["providers"][0]["version"] == version
