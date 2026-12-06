# Building and using the Terraform and OpenTofu images

Steps and commands only. [README.md](README.md) explains what each step does and why.

Run every command from the repository root, after `uv sync --locked`.

## TL;DR

Base engine image, with no baked modules and no providers:

```sh
uv run python images/terraform-sandbox/build_image.py --engine terraform --profile builtin
```

Use `--engine opentofu` for OpenTofu, or `--profile random` to add the `random` provider.

Terraform image with the Azure Verified Modules catalog baked in:

```sh
uv run python images/terraform-sandbox/build_image.py --engine terraform --profile builtin && docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-terraform:1.16.6-builtin --build-arg MODULE_ARCHIVES=avm-archives --build-arg MANIFEST=dependencies.terraform-avm.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-terraform:1.16.6-avm-1 images/terraform-sandbox
```

The build downloads about 540 MB and produces an image of about 3.4 GB.

OpenTofu image with its pinned providers baked in:

```sh
uv run python images/terraform-sandbox/build_image.py --engine opentofu --profile builtin && docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-opentofu:1.13.11-builtin --build-arg MANIFEST=dependencies.opentofu-providers.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-opentofu:1.13.11-providers-1 images/terraform-sandbox
```

The build downloads about 130 MB and produces an image of about 1.2 GB.

## Build an engine image

Use the builder, not `docker build`.

```sh
uv run python images/terraform-sandbox/build_image.py --engine terraform --profile builtin
uv run python images/terraform-sandbox/build_image.py --engine opentofu --profile builtin
uv run python images/terraform-sandbox/build_image.py --engine terraform --profile random
uv run python images/terraform-sandbox/build_image.py --engine opentofu --profile random
```

The default tags are `maf-terraform:1.16.6-builtin`, `maf-terraform:1.16.6-random`, `maf-opentofu:1.13.11-builtin` and `maf-opentofu:1.13.11-random`. `--tag` sets another tag.

Read an image's engine labels:

```sh
docker image inspect maf-terraform:1.16.6-builtin --format '{{json .Config.Labels}}'
```

To upgrade an engine, change its version, URL and digest in [image.json](image.json), then rebuild.

To add a provider profile, put its manifest next to `image.json`, map the profile name to that file name in `image.json`, then build with `--profile <name>`.

## Try an image

```sh
uv run python images/terraform-sandbox/example.py --engine terraform --image maf-terraform:1.16.6-builtin
uv run python images/terraform-sandbox/example.py --engine opentofu --image maf-opentofu:1.13.11-builtin
uv run python images/terraform-sandbox/example.py --engine terraform --image maf-terraform:1.16.6-random --provider
uv run python images/terraform-sandbox/example.py --engine opentofu --image maf-opentofu:1.13.11-random --provider
```

## Build a prepared image

1. Build the `builtin` image of the same engine from this checkout.
2. Build [prepared.Dockerfile](prepared.Dockerfile) from `images/terraform-sandbox`, naming the manifest. Preparation runs inside the build.
3. Export the prepared directory with `--target prepared`, and try the image with it.

```sh
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-terraform:1.16.6-builtin --build-arg MANIFEST=dependencies.terraform.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-terraform:1.16.6-prepared images/terraform-sandbox
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-terraform:1.16.6-builtin --build-arg MANIFEST=dependencies.terraform.json -f images/terraform-sandbox/prepared.Dockerfile --target prepared --output type=local,dest=dist/dependencies/terraform images/terraform-sandbox
uv run python images/terraform-sandbox/example.py --engine terraform --image maf-terraform:1.16.6-prepared --prepared dist/dependencies/terraform
```

The same three commands build the OpenTofu one:

```sh
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-opentofu:1.13.11-builtin --build-arg MANIFEST=dependencies.opentofu.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-opentofu:1.13.11-prepared images/terraform-sandbox
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-opentofu:1.13.11-builtin --build-arg MANIFEST=dependencies.opentofu.json -f images/terraform-sandbox/prepared.Dockerfile --target prepared --output type=local,dest=dist/dependencies/opentofu images/terraform-sandbox
uv run python images/terraform-sandbox/example.py --engine opentofu --image maf-opentofu:1.13.11-prepared --prepared dist/dependencies/opentofu
```

Keep the exported directory in trusted storage. To rebuild from it without preparing again, add `--build-context prepared=<directory>` and drop `MANIFEST`. Deploy by image ID or digest, not by tag.

## Build an image with two provider lines

This small OpenTofu example offers AzureRM 4.x and 5.x in the same mirror. Each policy entry chooses its newest admitted release; `--check` reports drift if either line has advanced since generation.

```sh
uv run python scripts/terraform_manifest.py --policy images/terraform-sandbox/dependencies.opentofu-multiversion.policy.json --output images/terraform-sandbox/dependencies.opentofu-multiversion.json
uv run python scripts/terraform_manifest.py --policy images/terraform-sandbox/dependencies.opentofu-multiversion.policy.json --output images/terraform-sandbox/dependencies.opentofu-multiversion.json --check
uv run python images/terraform-sandbox/build_image.py --engine opentofu --profile builtin
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-opentofu:1.13.11-builtin --build-arg MANIFEST=dependencies.opentofu-multiversion.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-opentofu:1.13.11-multiversion images/terraform-sandbox
MAF_OPENTOFU_MULTIVERSION_IMAGE=maf-opentofu:1.13.11-multiversion uv run pytest -q tests/test_terraform_multiversion_offline.py
```

The six Docker cases use `--network=none`: one root per line, a supplied `h1:` lock for each version under a constraint admitting both, and a mismatched hash for each version. Supplied locks and source files must remain unchanged. The image build also initializes both provider versions offline. See [README.md](README.md#generating-a-manifest) for catalog selection and size limits.

## Build an image with Azure Verified Modules

For the OpenTofu catalogue image and manifest generation, see [OpenTofu AVM](OPENTOFU-AVM.md). The Terraform instructions below use [dependencies.terraform-avm.policy.json](dependencies.terraform-avm.policy.json) for the whole catalog. [dependencies.terraform-avm-network.policy.json](dependencies.terraform-avm-network.policy.json) is the small graph CI builds; the steps are the same with its file names.

### 1. Change the policy

- To approve a provider, add it to `providers` with a version bound.
- To bake a module outside the catalog, add it to `registry_modules` with a version constraint.
- To leave a catalog module out, add it to `catalog.exclude` with a reason.
- To skip an incompatible release and keep an older compatible version, include the exact `version` in the exclusion.

### 2. Generate the manifest

Set `GITHUB_TOKEN` first to avoid GitHub's rate limit. The full catalogue uses [SOKOLAI source-built providers](AVM.md#provider-build-identity); export the locked packages first so the generator can verify their bytes. Compilation can take substantially longer than catalogue resolution. The small network fixture still uses upstream packages and does not need this export or `--provider-builds`.

```sh
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg MANIFEST=dependencies.terraform-avm.json -f images/terraform-sandbox/prepared.Dockerfile --target provider-packages --output type=local,dest=dist/provider-builds images/terraform-sandbox
```

```sh
uv run python scripts/terraform_manifest.py --policy images/terraform-sandbox/dependencies.terraform-avm.policy.json --output images/terraform-sandbox/dependencies.terraform-avm.json --provider-builds dist/provider-builds
```

Check that the committed manifest still matches the policy:

```sh
uv run python scripts/terraform_manifest.py --policy images/terraform-sandbox/dependencies.terraform-avm.policy.json --output images/terraform-sandbox/dependencies.terraform-avm.json --provider-builds dist/provider-builds --check
```

### 3. Review the change

Review the manifest diff, and read the module code at each new commit. Read the `excluded` list too: each entry is a root that did not bake, with the reason.

To check a module pin by hand:

1. `curl -sI https://registry.terraform.io/v1/modules/<namespace>/<name>/<system>/<version>/download` returns `X-Terraform-Get` with `?ref=<commit>`. Check that the repository tag for that version names the same commit.
2. Download `https://codeload.github.com/<owner>/<repository>/zip/<commit>`, review it, and compare its SHA-256 with the pin.
3. Read every module directory the root loads, and compare its calls with `graph`.

For an upstream provider artifact, compare its digest with the release `SHA256SUMS` and the registry's download metadata. For a source build, also review the pinned source, dependency overrides, retained notices and generated module/package hashes; the installed package intentionally has a different digest. A refresh that changes a provider identity refuses to reuse the old build lock. Resolve it into a separate proposed manifest and add a reviewed source-build recipe before replacing the catalogue.

To prepare replacement hashes after changing a source-build recipe, build the toolchain and write to a separate output manifest:

```sh
mkdir -p dist/provider-builds
docker build --platform linux/amd64 -f images/terraform-sandbox/prepared.Dockerfile --target provider-toolchain -t maf-provider-toolchain images/terraform-sandbox
docker run --rm --platform linux/amd64 --mount type=bind,src="$PWD",dst=/src,readonly --mount type=bind,src="$PWD/dist/provider-builds",dst=/out maf-provider-toolchain python3 /src/images/terraform-sandbox/build_providers.py --manifest /src/images/terraform-sandbox/dependencies.terraform-avm.json --output /out/builds --update-lock /out/proposed.json
```

Review `dist/provider-builds/proposed.json` before copying it to the catalogue. The normal build below runs with lock updates disabled and refuses non-reproducible packages. Retain the source notices and complete the image security and offline qualification gates before publication.

### 4. Build

Tag with the engine version, the profile and a revision you never reuse.

```sh
uv run python images/terraform-sandbox/build_image.py --engine terraform --profile builtin
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-terraform:1.16.6-builtin --build-arg MODULE_ARCHIVES=avm-archives --build-arg MANIFEST=dependencies.terraform-avm.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-terraform:1.16.6-avm-1 images/terraform-sandbox
```

Export the prepared directory to keep it, or to run the checks:

```sh
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-terraform:1.16.6-builtin --build-arg MODULE_ARCHIVES=avm-archives --build-arg MANIFEST=dependencies.terraform-avm.json -f images/terraform-sandbox/prepared.Dockerfile --target prepared --output type=local,dest=dist/dependencies/terraform-avm images/terraform-sandbox
```

If an offline probe fails, the build prints that root's `init` output. Add the module to `catalog.exclude` with a reason, then regenerate and rebuild.

If preparation refuses first, its message names the artifact, its URL and the HTTP status a response carried. A 404 says only that this artifact URL is gone, and a renamed repository, a rewritten history or a transient failure produce one as readily as a withdrawal does, so confirm before removing anything. Retry the request, then ask the registry (`/v1/modules/<namespace>/<name>/<system>`) and GitHub (`/repos/<owner>/<repository>`) whether they still know the module. Only once all three are gone is the pin withdrawn: drop it from `registry_modules`, record it in `excluded`, and add it to `catalog.exclude` if it should stay out of a later regeneration.

### 5. Import it for ACAS

Push the tag, then create a disk image from it, as the [Bicep image guide](../bicep-sandbox/README.md#import-it-into-the-sandbox-group) describes. Never overwrite an imported tag; bump the revision instead.

```sh
docker tag maf-terraform:1.16.6-avm-1 <registry>.azurecr.io/maf-terraform:1.16.6-avm-1
docker push <registry>.azurecr.io/maf-terraform:1.16.6-avm-1
export ACA_SUBSCRIPTION=<sub-id> ACA_RESOURCE_GROUP=<sandbox-group-rg> ACA_REGION=<region>
aca sandboxgroup disk create --group <group> --image <registry>.azurecr.io/maf-terraform:1.16.6-avm-1 --name maf-terraform-1-16-6-avm-1 --username 00000000-0000-0000-0000-000000000000 --token "$(az acr login --name <registry> --expose-token --query accessToken -o tsv)"
```

Configure the ACAS backend with that registry and pass `image="maf-terraform:1.16.6-avm-1"` to `make_terraform_tools`.

## Reusing reviewed provider packages

The container release and image-security workflows restore provider ZIP snapshots through GitHub Actions cache before building profiles with source-built providers. Individual ZIP names bind the complete provider lock (source revision/archive, platform, Go version, dependency overrides, module hashes and expected package hash) and the builder, toolchain recipe and verification code. Build flags and ZIP packaging are included through the builder's source digest. The cache identity is independent of the consuming engine and profile. Lock updates always compile from source and cannot use the package cache.

A restored package is authenticated against its reviewed SHA-256 before its ZIP contents are read, then checked for archive limits, provenance and module-file hashes. Missing or rejected entries rebuild; unavailable cache writes do not discard a verified build. Atomic replacement exposes only complete ZIPs. Docker preparation checks the exported packages again through `built_provider`; the final image still runs its offline checks and fresh security assessment. No cache hit supplies release approval or security evidence.

Snapshots use the `provider-packages-v1` prefix, runner OS/architecture and a digest of the requested provider keys. On a set miss, the latest accessible snapshot under that prefix seeds the local directory; new verified packages are added and saved under the new set key. This permits overlap across profiles, but it is not a global union of every snapshot: independent concurrent snapshots can omit each other's additions, causing later cold builds. Individual package verification is authoritative even on an exact snapshot hit. GitHub's normal branch visibility, repository cache quota and eviction policy apply; PR caches do not seed protected-main releases. These are disposable caches, not release artifacts. Maintainers can delete a broken or oversized `provider-packages-v1-*` snapshot through Actions cache management; deleting it makes the next consumer rebuild. Concurrent saves of the same immutable snapshot key may lose the save race without failing image preparation.

For local reuse on a Docker host, keep the cache outside the checkout and export into an ignored directory:

```bash
python images/terraform-sandbox/prepare_providers.py prepare --profile terraform-avm --cache-directory "$HOME/.cache/maf-provider-packages" --output dist/provider-builds
docker build --platform linux/amd64 --build-context scripts=scripts --build-context provider-build=dist/provider-builds --build-arg BASE_IMAGE=maf-terraform:1.16.6-builtin --build-arg MODULE_ARCHIVES=avm-archives --build-arg MANIFEST=dependencies.terraform-avm.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-terraform:1.16.6-avm-1 images/terraform-sandbox
```

The helper uses the pinned provider toolchain and writes `providers.jsonl` with each provider's hit/miss/rejection, verification/build/total seconds and byte count, plus `summary.json` with total provider preparation time including toolchain setup and cache size. Workflow timing artifacts are retained for 14 days. Cache transport time and complete image preparation time remain visible in the job's step timings. The separate `Provider package cache qualification` workflow measures a cold Terraform random-provider profile and an overlapping OpenTofu random/null-provider profile on a fresh runner; it requires the shared provider to skip compilation and the additional provider to build. This bounded benchmark verifies cross-profile package reuse, not full AVM image qualification or a promised speedup for the entire catalogue.

## Build an OpenTofu image with pinned providers

This profile contains OpenTofu providers only. Use the [OpenTofu AVM profile](OPENTOFU-AVM.md) for baked registry modules. [dependencies.opentofu-providers.policy.json](dependencies.opentofu-providers.policy.json) names the providers, on `registry.opentofu.org`. The steps are those of the section above, without the module review.

### 1. Change the policy

Add an address to `providers` with a version bound, or remove one.

### 2. Generate the manifest

Set `GITHUB_TOKEN` first to avoid GitHub's rate limit.

```sh
uv run python scripts/terraform_manifest.py --policy images/terraform-sandbox/dependencies.opentofu-providers.policy.json --output images/terraform-sandbox/dependencies.opentofu-providers.json
```

`--check` fails instead of writing when the committed manifest no longer matches the policy.

### 3. Review the change

Review the manifest diff. To check a pin by hand, compare its digest with the release `SHA256SUMS` and with `https://registry.opentofu.org/v1/providers/<namespace>/<type>/<version>/download/linux/amd64`. That metadata decides the artifact: a provider OpenTofu rebuilds is served from `github.com/opentofu/` and carries a digest of its own, while a vendor-published release such as `azapi` is the same asset Terraform pins. Compare against the registry, not against the Terraform manifest.

### 4. Build

Tag with the engine version, the profile and a revision you never reuse.

```sh
uv run python images/terraform-sandbox/build_image.py --engine opentofu --profile builtin
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-opentofu:1.13.11-builtin --build-arg MANIFEST=dependencies.opentofu-providers.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-opentofu:1.13.11-providers-1 images/terraform-sandbox
```

The build's offline probe initializes every pinned provider once through the launcher, and prints the `init` output of a probe that failed. Export the preparation and import the image for ACAS as the section above shows, with the OpenTofu tags.

## Build the OpenTofu platform image

Choose this separate profile for Databricks, Fabric/Power BI content, Azure DevOps, Entra or Power Platform roots. The [image guide](README.md#azure-platform-provider-image) lists its 12 pins and limitations. Keep the smaller provider image for roots that need only its seven providers.

```sh
uv run python scripts/terraform_manifest.py --policy images/terraform-sandbox/dependencies.opentofu-platform.policy.json --output images/terraform-sandbox/dependencies.opentofu-platform.json --check
uv run python images/terraform-sandbox/build_image.py --engine opentofu --profile builtin
docker build --platform linux/amd64 --build-context scripts=scripts --build-arg BASE_IMAGE=maf-opentofu:1.13.11-builtin --build-arg MANIFEST=dependencies.opentofu-platform.json -f images/terraform-sandbox/prepared.Dockerfile -t maf-opentofu:1.13.11-platform-1 images/terraform-sandbox
MAF_OPENTOFU_PLATFORM_IMAGE=maf-opentofu:1.13.11-platform-1 uv run pytest -q tests/test_opentofu_platform_offline.py
```

Set `GITHUB_TOKEN` for manifest generation to avoid GitHub API rate limits. The exact policy constraints keep `--check` stable when newer releases appear. To change a pin, edit the platform policy, run the generator without `--check`, review its manifest diff and use a new revision tag. The image build initializes all 12 providers offline; the suite validates resource schemas for the four named platforms without credentials or cloud deployment.

For ACAS, follow [Import it for ACAS](#5-import-it-for-acas) using repository `maf-opentofu`, tag `1.13.11-platform-1` and disk name `maf-opentofu-1-13-11-platform-1`. Record the imported disk size and wait for import readiness before running the suite. Pass `engine="opentofu"` and `image="maf-opentofu:1.13.11-platform-1"` to `make_terraform_tools`. Set `MAF_OPENTOFU_PLATFORM_ACAS_IMAGE` to that repository and tag, together with `ACAS_SANDBOX_ENDPOINT`, `ACAS_SANDBOX_SUBSCRIPTION_ID`, `ACAS_SANDBOX_RESOURCE_GROUP`, `ACAS_SANDBOX_GROUP` and `ACAS_SANDBOX_REGISTRY`, then run the same suite. Each ACAS case creates a billable sandbox and disposes it. Image build success does not establish ACAS import, disk size or runtime validation.

To run the larger Docker build in GitHub Actions, manually dispatch `terraform-live.yml` with `platform=true`. The default is false and scheduled/push runs do not build it. This job checks the manifest, builds the image and runs the platform suite; registry publication and ACAS import remain operator steps.

## Check an image

[README.md](README.md#verification) says what each suite proves.

- Package tests: `uv run pytest -q packages/maf-sandbox-terraform`
- Preparation: `uv run pytest -q tests/test_terraform_dependencies.py`
- Launcher module records: `uv run pytest -q tests/test_terraform_runner_modules.py`
- Custom provider profiles, built live: set `MAF_IMAGE_BUILD_TESTS=1`, then `uv run pytest -q tests/test_terraform_image_build.py -k live_build`
- Engine images on Docker: set `MAF_TERRAFORM_E2E_IMAGE` and `MAF_OPENTOFU_E2E_IMAGE` to the two `random` images, then `uv run pytest -q packages/maf-sandbox-terraform/tests/test_terraform_docker.py`
- Prepared images on Docker: set `MAF_TERRAFORM_PREPARED_IMAGE` and `MAF_OPENTOFU_PREPARED_IMAGE` to image IDs, and `MAF_TERRAFORM_PREPARED_DIR` and `MAF_OPENTOFU_PREPARED_DIR` to their exported prepared directories, then `uv run pytest -q tests/test_terraform_dependencies_docker.py`. Both engines need the image and the directory its own `dependencies.<engine>.json` produced.
- AVM image, catalog or network: set `MAF_TERRAFORM_AVM_DIR` to the exported prepared directory, then `uv run pytest -q tests/test_terraform_avm_offline.py`
  - For Docker, also set `MAF_TERRAFORM_AVM_IMAGE` to the local image.
  - For ACAS, also set `MAF_TERRAFORM_AVM_ACAS_IMAGE` to the imported `repository:tag`, and `ACAS_SANDBOX_ENDPOINT`, `ACAS_SANDBOX_SUBSCRIPTION_ID`, `ACAS_SANDBOX_RESOURCE_GROUP`, `ACAS_SANDBOX_GROUP` and `ACAS_SANDBOX_REGISTRY`. Each ACAS call creates one billable sandbox.
