# Changelog

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.5.0...maf-sandbox-mcp-v0.6.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.4.1...maf-sandbox-mcp-v0.5.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.4.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.4.0...maf-sandbox-mcp-v0.4.1) (2026-12-05)


### Fixes

* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.3.3...maf-sandbox-mcp-v0.4.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.3.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.3.2...maf-sandbox-mcp-v0.3.3) (2026-11-20)


### Fixes

* admit the maf-sandbox 0.54 line in the ten dependents still capped below it ([#2713](https://github.com/sokolaidev/maf-extensions/issues/2713)) ([2d461f6](https://github.com/sokolaidev/maf-extensions/commit/2d461f6cee586245d98d6ebe6e714023680ab1fe))
* require maf-sandbox 0.54.0 in the packages that use it ([#2730](https://github.com/sokolaidev/maf-extensions/issues/2730)) ([7182993](https://github.com/sokolaidev/maf-extensions/commit/71829930236e8235dac89b0091517065014e3029))

## [0.3.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.3.1...maf-sandbox-mcp-v0.3.2) (2026-11-07)


### Fixes

* **mcp:** allow installation with maf-sandbox-bicep 0.26 ([#2552](https://github.com/sokolaidev/maf-extensions/issues/2552)) ([0ff308e](https://github.com/sokolaidev/maf-extensions/commit/0ff308e91e2980c23dde69a3a59d8c519f5b59c3))

## [0.3.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.3.0...maf-sandbox-mcp-v0.3.1) (2026-11-05)


### Fixes

* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))
* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.2.0...maf-sandbox-mcp-v0.3.0) (2026-10-29)


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.1.1...maf-sandbox-mcp-v0.2.0) (2026-10-19)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-mcp-v0.1.0...maf-sandbox-mcp-v0.1.1) (2026-10-17)


### Fixes

* **mcp:** support MCP SDK 1.30.0 in the bounded HTTP worker ([#1999](https://github.com/sokolaidev/maf-extensions/issues/1999)) ([9b7e0ce](https://github.com/sokolaidev/maf-extensions/commit/9b7e0ce11230ae300ded5eccfa3ec3a49ee789c0))

## 0.1.0 (2026-10-15)


### Features

* serve Bicep validation through an installable MCP worker ([#1920](https://github.com/sokolaidev/maf-extensions/issues/1920)) ([8dc6b37](https://github.com/sokolaidev/maf-extensions/commit/8dc6b37fb5d8fc889111e610db6a04cfb273e0b7))


### Fixes

* let maf-sandbox-mcp install beside maf-sandbox-bicep 0.23 and maf-sandbox-docker 0.28 ([#1931](https://github.com/sokolaidev/maf-extensions/issues/1931)) ([809e522](https://github.com/sokolaidev/maf-extensions/commit/809e522a50db4d72080f9ddacf1b67a6fcce6c82))
* **mcp:** require maf-sandbox 0.50.0 and admit the 0.50 line ([#1938](https://github.com/sokolaidev/maf-extensions/issues/1938)) ([220b5e7](https://github.com/sokolaidev/maf-extensions/commit/220b5e7d619d9cdb9b5f90952be7c3586e2c0817))
