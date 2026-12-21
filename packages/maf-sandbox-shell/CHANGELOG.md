# Changelog

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.6.0...maf-sandbox-shell-v0.7.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.5.2...maf-sandbox-shell-v0.6.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.5.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.5.1...maf-sandbox-shell-v0.5.2) (2026-12-10)


### Fixes

* **shell:** accept PowerShell 7.6.11 reports from OpenSSL 4 images ([#3311](https://github.com/sokolaidev/maf-extensions/issues/3311)) ([f6596a8](https://github.com/sokolaidev/maf-extensions/commit/f6596a8546579bcc29aec9c7e84f67c6de3a5427))

## [0.5.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.5.0...maf-sandbox-shell-v0.5.1) (2026-12-05)


### Fixes

* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.4.0...maf-sandbox-shell-v0.5.0) (2026-11-24)


### Features

* name trusted input files in shell and Terraform/OpenTofu diagnostics ([#2959](https://github.com/sokolaidev/maf-extensions/issues/2959)) ([992033e](https://github.com/sokolaidev/maf-extensions/commit/992033e002d37efe71aab73227d4aae3c1d46299))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.3.0...maf-sandbox-shell-v0.4.0) (2026-11-21)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.2.1...maf-sandbox-shell-v0.3.0) (2026-11-20)


### Features

* **sandbox:** expose fixed result sentences on attached tools ([#2683](https://github.com/sokolaidev/maf-extensions/issues/2683)) ([822f8bf](https://github.com/sokolaidev/maf-extensions/commit/822f8bf4efdd3c7fbcb050db8a1b82c57fd4258a))


### Fixes

* preserve sandbox diagnostics with FIDES quarantine disabled ([#2668](https://github.com/sokolaidev/maf-extensions/issues/2668)) ([ed3cede](https://github.com/sokolaidev/maf-extensions/commit/ed3ceded1c2de309ed4d707f396f90906cec20a7))

## [0.2.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.2.0...maf-sandbox-shell-v0.2.1) (2026-11-05)


### Fixes

* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))
* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.1.1...maf-sandbox-shell-v0.2.0) (2026-10-28)


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-shell-v0.1.0...maf-sandbox-shell-v0.1.1) (2026-10-25)


### Fixes

* **shell:** support patched interpreters in the Wolfi validation image ([#2181](https://github.com/sokolaidev/maf-extensions/issues/2181)) ([6fe64b3](https://github.com/sokolaidev/maf-extensions/commit/6fe64b36ffbab1b864c3490b24c188789af90e72))
* **shell:** update image dependencies and qualify both validation tools ([#2168](https://github.com/sokolaidev/maf-extensions/issues/2168)) ([c4e12b8](https://github.com/sokolaidev/maf-extensions/commit/c4e12b8c3594c7dccbebe3351b2924ca93072051))

## 0.1.0 (2026-10-24)


### Features

* **shell:** validate shell scripts with audited suppressions ([#2097](https://github.com/sokolaidev/maf-extensions/issues/2097)) ([e0dea72](https://github.com/sokolaidev/maf-extensions/commit/e0dea72c32b6e09e112ad25e8655776f17cabc37))
