"""The launcher's offline module records and provider-link refusals, checked host-side."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

_SOURCE = Path(__file__).resolve().parents[1] / "images/terraform-sandbox/runner.py"
_SPEC = importlib.util.spec_from_file_location("terraform_runner", _SOURCE)
assert _SPEC is not None and _SPEC.loader is not None
runner = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(runner)

NETWORK = "registry.terraform.io/Azure/network/azurerm"
SHARED = "registry.terraform.io/Azure/shared/azure"
NESTED = {"source": SHARED, "version": "0.6.0", "package": "shared", "dir": "."}
PACKAGES = [
    {
        "name": "network",
        "source": NETWORK,
        "version": "1.2.3",
        "inventories": {
            ".": [
                {"key": "shared", **NESTED},
                {
                    "key": "subnet",
                    "source": "./modules/subnet",
                    "package": "network",
                    "dir": "modules/subnet",
                },
            ],
            "modules/subnet": [{"key": "shared", **NESTED}],
        },
    },
    {"name": "shared", "source": SHARED, "version": "0.6.0", "inventories": {".": []}},
]


def test_native_calls_ignore_comments_heredocs_templates_and_nested_objects():
    text = """
# module "commented" { source = "Azure/x/azurerm" }
/* module "block_comment" {
  source = "Azure/x/azurerm"
} */
locals {
  policy = <<-EOT
    module "heredoc" {
      source = "Azure/x/azurerm"
    }
  EOT
  template = "${jsonencode({ "}" = "{" })}"
}
module "network" {
  source  = "Azure/network/azurerm" # pinned below
  version = "~> 1.2"
  tags = {
    source = "not-an-argument"
  }
  subnets = { for name in ["a"] : name => { source = "x" } }
}
module wrapper { source = "../wrapper" }
"""
    assert runner._hcl_module_calls(text) == {
        "network": {"source": "Azure/network/azurerm", "version": "~> 1.2"},
        "wrapper": {"source": "../wrapper"},
    }


@pytest.mark.parametrize(
    "body",
    [
        'source = "${var.prefix}/network/azurerm"',
        "source = local.source",
        'source = "Azure/network/azurerm" == "x"',
        'source = "Azure/\\u006eetwork/azurerm"',
        'source = "a"\n  source = "b"',
    ],
)
def test_native_sources_that_are_not_single_literals_record_nothing(body):
    assert runner._hcl_module_calls(f'module "network" {{\n  {body}\n}}\n') == {
        "network": {"source": None}
    }


@pytest.mark.parametrize(
    "text",
    ['module "network" {\n', "locals {\n  x = <<EOT\nnever closed\n}\n", 'x = "${"\n', "}\n"],
)
def test_native_syntax_this_reader_cannot_follow_is_refused(text):
    with pytest.raises(ValueError):
        runner._hcl_module_calls(text)


def test_repeated_native_labels_record_nothing():
    text = 'module "a" {\n  source = "./x"\n}\nmodule "a" {\n  source = "./y"\n}\n'
    assert runner._hcl_module_calls(text) == {"a": None}


def test_json_calls_accept_literals_and_refuse_duplicate_keys():
    document = {
        "module": {
            "a": {"source": "Azure/x/azurerm", "version": "1.0.0"},
            "b": {"source": "${var.x}"},
        }
    }
    assert runner._json_module_calls(json.dumps(document)) == {
        "a": {"source": "Azure/x/azurerm", "version": "1.0.0"},
        "b": {"source": None},
    }
    with pytest.raises(ValueError):
        runner._json_module_calls('{"module": {"a": {"source": "./x", "source": "./y"}}}')


def test_directory_calls_apply_override_files_and_drop_ambiguous_labels(tmp_path):
    (tmp_path / "main.tf").write_text(
        'module "network" {\n  source  = "Azure/network/azurerm"\n  version = "1.0.0"\n}\n'
        'module "twice" {\n  source = "./a"\n}\n'
    )
    (tmp_path / "other.tf.json").write_text('{"module": {"twice": {"source": "./b"}}}')
    (tmp_path / "versions_override.tf").write_text('module "network" {\n  version = "1.2.3"\n}\n')
    (tmp_path / "unreadable.tf").write_text('module "broken" {\n')
    (tmp_path / ".hidden.tf").write_text('module "hidden" {\n  source = "./h"\n}\n')
    (tmp_path / "notes.txt").write_text('module "text" {\n  source = "./t"\n}\n')
    assert runner.directory_module_calls(tmp_path) == {
        "network": {"source": "Azure/network/azurerm", "version": "1.2.3"}
    }


def test_records_follow_project_modules_and_expand_baked_inventories(tmp_path):
    project = tmp_path / "project"
    (project / "root").mkdir(parents=True)
    (project / "wrapper").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (project / "root" / "main.tf").write_text(
        'module "direct" {\n  source  = "azure/network/azurerm"\n  version = "~> 1.2"\n}\n'
        'module "explicit" {\n  source = "Registry.Terraform.IO/Azure/shared/azure"\n}\n'
        'module "foreign" {\n  source = "example.com/Azure/network/azurerm"\n}\n'
        'module "outside" {\n  source = "../../elsewhere"\n}\n'
        'module "unbaked" {\n  source = "Azure/other/azurerm"\n}\n'
        'module "subdir" {\n  source = "Azure/network/azurerm//modules/subnet"\n}\n'
        'module "wrapper" {\n  source = "./../wrapper/"\n}\n'
    )
    (project / "wrapper" / "main.tf").write_text(
        'module "inner" {\n  source  = "Azure/network/azurerm"\n  version = "1.2.3"\n}\n'
    )
    records = runner.module_records(project / "root", project, PACKAGES)
    registry = "/opt/maf-terraform/registry"

    def network(key: str, source: str) -> list[dict[str, str]]:
        return [
            {"Key": key, "Source": source, "Version": "1.2.3", "Dir": f"{registry}/network"},
            {
                "Key": f"{key}.shared",
                "Source": SHARED,
                "Version": "0.6.0",
                "Dir": f"{registry}/shared",
            },
            {
                "Key": f"{key}.subnet",
                "Source": "./modules/subnet",
                "Dir": f"{registry}/network/modules/subnet",
            },
        ]

    assert records == [
        {"Key": "", "Source": "", "Dir": "."},
        *network("direct", "registry.terraform.io/azure/network/azurerm"),
        {"Key": "explicit", "Source": SHARED, "Version": "0.6.0", "Dir": f"{registry}/shared"},
        {
            "Key": "subdir",
            "Source": NETWORK + "//modules/subnet",
            "Version": "1.2.3",
            "Dir": f"{registry}/network/modules/subnet",
        },
        {"Key": "subdir.shared", "Source": SHARED, "Version": "0.6.0", "Dir": f"{registry}/shared"},
        {"Key": "wrapper", "Source": "../wrapper", "Dir": "../wrapper"},
        *network("wrapper.inner", NETWORK),
    ]


def test_records_stop_at_the_bound(tmp_path, monkeypatch):
    (tmp_path / "main.tf").write_text(
        "".join(
            f'module "m{index}" {{\n  source = "Azure/shared/azure"\n}}\n' for index in range(5)
        )
    )
    monkeypatch.setattr(runner, "MAX_RECORDS", 3)
    assert len(runner.module_records(tmp_path, tmp_path, PACKAGES)) == 3


def test_inventory_naming_an_unbaked_package_is_an_error(tmp_path):
    (tmp_path / "main.tf").write_text('module "n" {\n  source = "Azure/network/azurerm"\n}\n')
    broken = [PACKAGES[0]]
    with pytest.raises(ValueError, match="unbaked"):
        runner.module_records(tmp_path, tmp_path, broken)


def _versions(*versions: str) -> list[dict]:
    return [
        {
            "name": f"shared-{version}",
            "source": SHARED,
            "version": version,
            "inventories": {".": []},
        }
        for version in versions
    ]


@pytest.fixture
def run_init(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, "INSTALL", tmp_path)
    monkeypatch.setattr(runner, "BIN", tmp_path)
    (tmp_path / "project").mkdir()

    def run(engine, packages, stderr, *, code=1, remaining=runner.OUTPUT_LIMIT):
        (tmp_path / ("terraform" if engine == "terraform" else "tofu")).write_bytes(b"fixture")
        metadata = {
            "engine": engine,
            "profile": "prepared",
            "version": "1.0.0",
            "binary_sha256": hashlib.sha256(b"fixture").hexdigest(),
        }
        (tmp_path / "engine.json").write_text(json.dumps(metadata))
        (tmp_path / "dependencies.json").write_text(json.dumps({"registry_modules": packages}))

        def execute_phase(self, command, cwd):
            if command[1] == "version":
                return {"exit_code": 0, "stdout": '{"terraform_version":"1.0.0"}', "stderr": ""}
            if command[1] == "init":
                self.remaining = remaining
                return {"exit_code": code, "stdout": "", "stderr": stderr}
            return {"exit_code": 0, "stdout": "", "stderr": ""}

        monkeypatch.setattr(runner.Supervisor, "execute_phase", execute_phase)
        result = runner.execute(engine, ".", 10)
        assert result["error"] is None, result
        assert result["phases"]["init"]["exit_code"] == code
        return result["phases"]["init"]["stderr"]

    return run


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_failed_init_reports_only_the_registry_calls_the_image_cannot_serve(engine, run_init):
    host = runner.REGISTRY_HOSTS[engine]
    foreign = "registry.terraform.io" if engine == "opentofu" else "example.com"
    packages = _versions("0.6.0", "0.7.1")
    for package in packages:
        package["source"] = f"{host}/Azure/shared/azure"
    calls = {
        "recorded": {"source": "Azure/shared/azure", "version": "0.6.0"},
        "pin": {"source": f"{host}/azure/shared/azure", "version": "0.6.4"},
        "foreign": {"source": f"{foreign}/Azure/other/azure"},
        "child": {"source": "./child"},
    }
    Path("project/main.tf.json").write_text(json.dumps({"module": calls}))
    Path("project/child").mkdir()
    Path("project/child/main.tf").write_text(
        'module "absent" {\n source = "Azure/absent/azure"\n version = "1.2.3"\n}'
    )
    stderr = f"host {foreign} does not\nprovide a modules service"
    expected = [stderr]
    if engine == "opentofu":
        expected.append(
            "For a baked OpenTofu module, remove the registry.terraform.io/ prefix "
            "from the module source.\n"
        )
    expected.extend(
        [
            f'module "child.absent": {host}/Azure/absent/azure is not baked in this image. Requested version: "1.2.3".',
            (
                f'module "pin": no baked version of {host}/azure/shared/azure was selected '
                'for "0.6.4". Baked versions: 0.6.0, 0.7.1.'
            ),
        ]
    )
    assert run_init(engine, packages, stderr) == "\n".join(expected)


@pytest.mark.parametrize(
    "code,remaining,show_hint", [(1, 200, True), (1, 8, False), (0, 200, False)]
)
def test_empty_catalogue_appends_whole_hints_only_after_failed_init(
    run_init, code, remaining, show_hint
):
    Path("project/main.tf").write_text('module "missing" { source = "Azure/absent/azure" }')
    stderr = "engine diagnostic"
    actual = run_init("terraform", [], stderr, code=code, remaining=remaining)
    hint = (
        '\nmodule "missing": registry.terraform.io/Azure/absent/azure is not baked in this image.'
    )
    assert actual == stderr + (hint if show_hint else "")


@pytest.mark.parametrize("source", ["./invalid\x00path", "./unreadable"])
def test_empty_catalogue_keeps_sibling_hints_after_an_unreadable_local_source(
    run_init, monkeypatch, source
):
    unreadable = Path("project/unreadable").resolve()
    unreadable.mkdir()
    iterdir = Path.iterdir

    def list_directory(path):
        if path == unreadable:
            raise PermissionError(path)
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", list_directory)
    calls = {"bad": {"source": source}, "missing": {"source": "Azure/absent/azure"}}
    Path("project/main.tf.json").write_text(json.dumps({"module": calls}))
    assert run_init("terraform", [], "invalid source") == (
        'invalid source\nmodule "missing": registry.terraform.io/Azure/absent/azure '
        "is not baked in this image."
    )


@pytest.mark.parametrize(
    "argument,expected",
    [
        ("", "0.7.1"),
        ('version = "~> 0.6.0"\n', "0.6.4"),
        ('version = "= 0.6.0"\n', "0.6.0"),
        ('version = ">= 0.6, < 0.7"\n', "0.6.4"),
        ('version = "~> 0.8"\n', None),
        ('version = "~> 0"\n', None),
        ("version = var.pin\n", None),
    ],
)
def test_calls_record_the_newest_baked_version_their_constraint_admits(
    tmp_path, argument, expected
):
    (tmp_path / "main.tf").write_text(
        f'module "shared" {{\n  source = "Azure/shared/azure"\n  {argument}}}\n'
    )
    records = runner.module_records(tmp_path, tmp_path, _versions("0.6.0", "0.7.1", "0.6.4"))
    assert [record.get("Version") for record in records[1:]] == ([expected] if expected else [])


@pytest.mark.parametrize(
    "source",
    [
        "Azure/network/azurerm//modules/absent",
        "Azure/network/azurerm//modules/../modules/subnet",
        "Azure/network/azurerm//./modules/subnet",
    ],
)
def test_subdirectory_calls_need_a_baked_clean_directory(tmp_path, source):
    (tmp_path / "main.tf").write_text(f'module "x" {{\n  source = "{source}"\n}}\n')
    assert runner.module_records(tmp_path, tmp_path, PACKAGES) == [
        {"Key": "", "Source": "", "Dir": "."}
    ]


def test_native_reader_reads_crlf_heredocs_and_an_attribute_named_in():
    text = (
        "terraform {\r\n  required_providers {\r\n"
        '    azapi = { source = "Azure/azapi", version = "~> 2.4" }\r\n'
        '    random = "~> 3.5"\r\n  }\r\n}\r\n'
        'locals {\r\n  in = [\r\n    "a",\r\n  ]\r\n'
        '  doc = <<-EOT\r\n    "unbalanced { quote\r\n  EOT\r\n}\r\n'
        'resource "azapi_resource" this {}\r\n'
    )
    terraform, locals_, resource = runner.parse_hcl(text)
    ((_, _, providers),) = terraform[2]
    assert providers == [
        ("azapi", None, {"source": "Azure/azapi", "version": "~> 2.4"}),
        ("random", None, "~> 3.5"),
    ]
    assert [name for name, _, _ in locals_[2]] == ["in", "doc"]
    assert resource[:2] == ("resource", ["azapi_resource", "this"])


def test_objects_with_computed_keys_or_duplicates_are_not_literal():
    (_, _, value), (_, _, repeated) = runner.parse_hcl(
        'a = { (var.k) = "x" }\nb = { source = "x", source = "y" }\n'
    )
    assert value is None
    assert repeated == {"source": None}


@pytest.mark.parametrize(
    "version,constraint,expected",
    [("1.2.3", "~> 1.2", True), ("2.0.0", "~> 1.2", False), ("0.6.4", "~> 0.6.0", True)],
)
def test_launcher_constraints_follow_the_preparer(version, constraint, expected):
    assert runner.satisfies(version, constraint) is expected


@pytest.mark.parametrize(
    "version,constraint", [("1.0.0", "~> 1"), ("1.0.0-rc1", "1.0.0"), ("1.0.0", "v1")]
)
def test_launcher_refuses_constraint_syntax_it_cannot_decide(version, constraint):
    with pytest.raises(ValueError):
        runner.satisfies(version, constraint)


MIRROR_PACKAGE = (
    "/opt/maf-terraform/mirror"
    "/registry.terraform.io/hashicorp/random/3.7.2/linux_amd64"
    "/terraform-provider-random_v3.7.2"
)


def _package(data: Path) -> Path:
    return data / "providers/registry.terraform.io/hashicorp/random/3.7.2/linux_amd64"


def _link(entry: Path, target: str) -> None:
    """Create one symlink; Windows may refuse without developer mode enabled."""
    try:
        entry.symlink_to(target)
    except OSError:
        pytest.skip("Windows cannot always create symlinks")


def test_providers_installed_by_link_into_the_mirror_pass(tmp_path):
    data = tmp_path / "data"
    runner.refuse_copied_providers(data)
    _package(data).mkdir(parents=True)
    _link(_package(data) / "terraform-provider-random_v3.7.2", MIRROR_PACKAGE)
    runner.refuse_copied_providers(data)


def test_a_copied_provider_under_the_data_directory_is_refused(tmp_path):
    data = tmp_path / "data"
    _package(data).mkdir(parents=True)
    (_package(data) / "terraform-provider-random_v3.7.2").write_bytes(b"copied bytes")
    with pytest.raises(ValueError, match="copied"):
        runner.refuse_copied_providers(data)


def test_a_provider_link_pointing_outside_the_mirror_is_refused(tmp_path):
    data = tmp_path / "data"
    _package(data).mkdir(parents=True)
    _link(
        _package(data) / "terraform-provider-random_v3.7.2", "/etc/terraform-provider-random_v3.7.2"
    )
    with pytest.raises(ValueError, match="outside"):
        runner.refuse_copied_providers(data)


TOFU_MIRROR = "/opt/maf-terraform/mirror/registry.opentofu.org/hashicorp/random/3.9.1/linux_amd64"


def _tofu_package(data: Path) -> Path:
    return data / "providers/registry.opentofu.org/hashicorp/random/3.9.1/linux_amd64"


def test_the_lock_opentofu_holds_beside_a_linked_package_passes(tmp_path):
    data = tmp_path / "data"
    package = _tofu_package(data)
    package.parent.mkdir(parents=True)
    _link(package, TOFU_MIRROR)
    package.with_name(package.name + ".lock").touch()
    runner.refuse_copied_providers(data)


def test_a_lock_holding_bytes_is_refused(tmp_path):
    data = tmp_path / "data"
    package = _tofu_package(data)
    package.parent.mkdir(parents=True)
    _link(package, TOFU_MIRROR)
    package.with_name(package.name + ".lock").write_bytes(b"provider bytes")
    with pytest.raises(ValueError, match="copied"):
        runner.refuse_copied_providers(data)


def test_a_lock_beside_a_copied_package_is_refused(tmp_path):
    data = tmp_path / "data"
    package = _tofu_package(data)
    package.mkdir(parents=True)
    package.with_name(package.name + ".lock").touch()
    with pytest.raises(ValueError, match="copied"):
        runner.refuse_copied_providers(data)


@pytest.mark.parametrize(
    "hashes,accepted",
    [
        ('["h1:ours"]', True),
        ('["zh:upstream", "h1:ours"]', True),
        ('["zh:upstream"]', False),
        ('["h1:other"]', False),
        ("[]", False),
        ('concat(["h1:ours"], [])', False),
    ],
)
def test_source_build_lock_requires_the_selected_package_hash(hashes, accepted):
    provider = {"source": "registry.terraform.io/azure/azapi", "version": "2.13.0", "h1": "h1:ours"}
    lock = f'provider "{provider["source"]}" {{\n version = "2.13.0"\n hashes = {hashes}\n}}'
    if accepted:
        runner.verify_source_build_locks(lock, [provider])
    else:
        with pytest.raises(ValueError, match="checksum mismatch"):
            runner.verify_source_build_locks(lock, [provider])


@pytest.mark.parametrize("change", ["missing", "version", "duplicate", "duplicate-hashes"])
def test_source_build_lock_refuses_missing_or_ambiguous_selection(change):
    provider = {"source": "registry.terraform.io/azure/azapi", "version": "2.13.0", "h1": "h1:ours"}
    lock = f'provider "{provider["source"]}" {{\n version = "2.13.0"\n hashes = ["h1:ours"]\n}}'
    if change == "missing":
        lock = ""
    elif change == "version":
        lock = lock.replace("2.13.0", "2.12.0")
    elif change == "duplicate":
        lock += "\n" + lock
    else:
        lock = lock.replace(" hashes =", ' hashes = ["h1:ours"]\n hashes =')
    with pytest.raises(ValueError):
        runner.verify_source_build_locks(lock, [provider])


@pytest.mark.parametrize("suffix", ["", ".json"])
def test_opentofu_module_records_follow_extension_precedence_and_registry(tmp_path, suffix):
    packages = json.loads(
        json.dumps(PACKAGES).replace("registry.terraform.io", "registry.opentofu.org")
    )

    def content(source, version):
        if suffix:
            return json.dumps({"module": {"network": {"source": source, "version": version}}})
        return f'module "network" {{\n source = "{source}"\n version = "{version}"\n}}\n'

    (tmp_path / ("main.tf" + suffix)).write_text(content("Azure/network/azurerm", "0.0.0"))
    (tmp_path / ("main.tofu" + suffix)).write_text(content("Azure/network/azurerm", "1.2.3"))
    records = runner.module_records(tmp_path, tmp_path, packages, "opentofu")
    assert records[1]["Source"] == "registry.opentofu.org/Azure/network/azurerm"
    assert records[1]["Version"] == "1.2.3"
    assert records[2]["Source"] == SHARED.replace("terraform.io", "opentofu.org")
    assert runner.module_records(tmp_path, tmp_path, packages) == [
        {"Key": "", "Source": "", "Dir": "."}
    ]
    (tmp_path / ("selected_override.tofu" + suffix)).write_text(
        content("registry.terraform.io/Azure/network/azurerm", "1.2.3")
    )
    assert len(runner.module_records(tmp_path, tmp_path, packages, "opentofu")) == 1


@pytest.mark.parametrize("name", ["override.tofu.tf", "override.tf.tofu", "override.tf.json.tofu"])
def test_only_the_final_configuration_extension_marks_an_override(name):
    assert not runner.is_override(name)
