# Changelog

## [0.13.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.12.0...maf-sandbox-terraform-v0.13.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.12.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.11.1...maf-sandbox-terraform-v0.12.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.11.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.11.0...maf-sandbox-terraform-v0.11.1) (2026-12-05)


### Fixes

* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.11.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.10.0...maf-sandbox-terraform-v0.11.0) (2026-11-25)


### Features

* name trusted input files in shell and Terraform/OpenTofu diagnostics ([#2959](https://github.com/sokolaidev/maf-extensions/issues/2959)) ([992033e](https://github.com/sokolaidev/maf-extensions/commit/992033e002d37efe71aab73227d4aae3c1d46299))

## [0.10.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.9.0...maf-sandbox-terraform-v0.10.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.9.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.8.3...maf-sandbox-terraform-v0.9.0) (2026-11-20)


### Features

* **sandbox:** expose fixed result sentences on attached tools ([#2683](https://github.com/sokolaidev/maf-extensions/issues/2683)) ([822f8bf](https://github.com/sokolaidev/maf-extensions/commit/822f8bf4efdd3c7fbcb050db8a1b82c57fd4258a))


### Fixes

* preserve sandbox diagnostics with FIDES quarantine disabled ([#2668](https://github.com/sokolaidev/maf-extensions/issues/2668)) ([ed3cede](https://github.com/sokolaidev/maf-extensions/commit/ed3ceded1c2de309ed4d707f396f90906cec20a7))

## [0.8.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.8.2...maf-sandbox-terraform-v0.8.3) (2026-11-10)


### Fixes

* **terraform:** stage variable-value files the manifest names instead of refusing them ([#2610](https://github.com/sokolaidev/maf-extensions/issues/2610)) ([66fd995](https://github.com/sokolaidev/maf-extensions/commit/66fd995db600a8f94d9aaae28c3de828f9dd0233))

## [0.8.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.8.1...maf-sandbox-terraform-v0.8.2) (2026-11-05)


### Fixes

* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))
* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.8.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.8.0...maf-sandbox-terraform-v0.8.1) (2026-10-29)


### Miscellaneous

* document the main-ref maf-sandbox-terraform 0.8.0 artifacts ([#2299](https://github.com/sokolaidev/maf-extensions/issues/2299)) ([5aa37c9](https://github.com/sokolaidev/maf-extensions/commit/5aa37c9bfb3c2a2519c92351d2f6d28faa7c41b9))

## [0.8.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.7.0...maf-sandbox-terraform-v0.8.0) (2026-10-28)

> **Correction, added after the release.** The PyPI artifacts of this version were published from `main` rather than from the `maf-sandbox-terraform-v0.8.0` tag: the [publish run at the tag](https://github.com/sokolaidev/maf-extensions/actions/runs/40762812542) failed in its test gate, and the [replacement run](https://github.com/sokolaidev/maf-extensions/actions/runs/40798222793) was dispatched with `--ref main`. Their attestations therefore name `refs/heads/main`, which a consumer that requires the release tag's ref rejects. The replacement release is planned as `0.8.1`, published from its own tag, with no code change. The existing release and tag remain unchanged.


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.6.0...maf-sandbox-terraform-v0.7.0) (2026-10-19)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.6...maf-sandbox-terraform-v0.6.0) (2026-10-14)


### Features

* support MAF 1.21 across sandbox and compaction packages ([#1900](https://github.com/sokolaidev/maf-extensions/issues/1900)) ([ff70c0d](https://github.com/sokolaidev/maf-extensions/commit/ff70c0da983032c8aa6efcdeaa4f586183ffddec))

## [0.5.6](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.5...maf-sandbox-terraform-v0.5.6) (2026-10-06)


### Fixes

* require MAF 1.20 for session-bound tool approvals ([#1718](https://github.com/sokolaidev/maf-extensions/issues/1718)) ([c18ecbc](https://github.com/sokolaidev/maf-extensions/commit/c18ecbcc94fc3236729ffef74b4590707daa26a8))
* require maf-sandbox 0.48.0 in the dependents, and admit the 0.48 line ([#1747](https://github.com/sokolaidev/maf-extensions/issues/1747)) ([0926d2f](https://github.com/sokolaidev/maf-extensions/commit/0926d2f4a6944e2755a82ce187ef219ee227192b))

## [0.5.5](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.4...maf-sandbox-terraform-v0.5.5) (2026-10-04)


### Fixes

* require maf-sandbox 0.47.0 in the dependents, and admit the 0.47 line ([#1694](https://github.com/sokolaidev/maf-extensions/issues/1694)) ([232537f](https://github.com/sokolaidev/maf-extensions/commit/232537f579281e88ce50d0ff9a3915e8df085907))

## [0.5.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.3...maf-sandbox-terraform-v0.5.4) (2026-10-01)


### Fixes

* require maf-sandbox 0.46.0 in the dependents, and admit the 0.46 line ([#1619](https://github.com/sokolaidev/maf-extensions/issues/1619)) ([868fb2d](https://github.com/sokolaidev/maf-extensions/commit/868fb2d457409ccf099052333d473598db290f84))

## [0.5.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.2...maf-sandbox-terraform-v0.5.3) (2026-09-28)


### Fixes

* require maf-sandbox 0.45.0 in the dependents, and admit the 0.45 line ([#1546](https://github.com/sokolaidev/maf-extensions/issues/1546)) ([2c01a73](https://github.com/sokolaidev/maf-extensions/commit/2c01a738790c4ea2ba452c250715226916c20d20))

## [0.5.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.1...maf-sandbox-terraform-v0.5.2) (2026-09-26)


### Fixes

* require maf-sandbox 0.44.0 in the dependents, and admit the 0.44 line ([#1489](https://github.com/sokolaidev/maf-extensions/issues/1489)) ([90e5f6f](https://github.com/sokolaidev/maf-extensions/commit/90e5f6f04f87b18799536401eaab8b2e676be2af))

## [0.5.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.5.0...maf-sandbox-terraform-v0.5.1) (2026-09-24)


### Fixes

* require maf-sandbox 0.43.0 in the dependents, and admit the 0.43 line ([#1431](https://github.com/sokolaidev/maf-extensions/issues/1431)) ([3fb4272](https://github.com/sokolaidev/maf-extensions/commit/3fb4272bc047b35de34fd05e523d15ee7fb70be3))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.4.0...maf-sandbox-terraform-v0.5.0) (2026-09-22)


### Features

* **terraform:** expose trusted diagnostic summaries for repair loops ([#1394](https://github.com/sokolaidev/maf-extensions/issues/1394)) ([185f3b0](https://github.com/sokolaidev/maf-extensions/commit/185f3b0df0b05126aee7b27450a403eac241fd8b))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.3.0...maf-sandbox-terraform-v0.4.0) (2026-09-21)


### ⚠ BREAKING CHANGES

* **terraform:** answer with a verdict the model can read while the report stays hidden ([#1367](https://github.com/sokolaidev/maf-extensions/issues/1367))

### Features

* **terraform:** answer with a verdict the model can read while the report stays hidden ([#1367](https://github.com/sokolaidev/maf-extensions/issues/1367)) ([1c4d8bc](https://github.com/sokolaidev/maf-extensions/commit/1c4d8bce3cb2445a9cb0f2aad0f3abae777400e2))


### Fixes

* require the tested agent-framework-core 1.19 floor ([#1346](https://github.com/sokolaidev/maf-extensions/issues/1346)) ([cbbbec5](https://github.com/sokolaidev/maf-extensions/commit/cbbbec501d436cbb6098d6f184a2f60b6c444435))


### Documentation

* clarify package setup, usage and limits ([#1370](https://github.com/sokolaidev/maf-extensions/issues/1370)) ([b0dd379](https://github.com/sokolaidev/maf-extensions/commit/b0dd3791cb18fab0b7c565e327ee872b4620c6f7))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.2.0...maf-sandbox-terraform-v0.3.0) (2026-09-19)


### Features

* **terraform:** return formatted files through opt-in tools ([#1334](https://github.com/sokolaidev/maf-extensions/issues/1334)) ([8f9cc07](https://github.com/sokolaidev/maf-extensions/commit/8f9cc07811fe614dad1e0b9cd06371a68b728cb0))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.1.1...maf-sandbox-terraform-v0.2.0) (2026-09-19)


### ⚠ BREAKING CHANGES

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316))

### Features

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316)) ([a1a2dec](https://github.com/sokolaidev/maf-extensions/commit/a1a2dec8ff5bb936d4c044b666b74dd5dc4c9b1b))


### Fixes

* cap the agent-framework-core pairing below 1.19 in the dependents ([#1299](https://github.com/sokolaidev/maf-extensions/issues/1299)) ([4fb3393](https://github.com/sokolaidev/maf-extensions/commit/4fb3393ea4427285a7b6d5699849ec4786ea851e))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-terraform-v0.1.0...maf-sandbox-terraform-v0.1.1) (2026-09-17)


### Fixes

* **terraform:** say that terraform_validate does not rewrite files or return formatted text ([#1292](https://github.com/sokolaidev/maf-extensions/issues/1292)) ([f8297e5](https://github.com/sokolaidev/maf-extensions/commit/f8297e592cc0ad614ceddca2c897ae370119cd5f))

## 0.1.0 (2026-09-14)


### Features

* **terraform:** validate Terraform and OpenTofu configurations in offline sandboxes ([#1250](https://github.com/sokolaidev/maf-extensions/issues/1250)) ([73820c4](https://github.com/sokolaidev/maf-extensions/commit/73820c4a8cccd714ddbb266751a9ae681247394e))

## Changelog

This package has not yet been released.
