# Changelog

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.5.0...maf-sandbox-azure-pricing-v0.6.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.4.1...maf-sandbox-azure-pricing-v0.5.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.4.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.4.0...maf-sandbox-azure-pricing-v0.4.1) (2026-12-05)


### Fixes

* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.3.0...maf-sandbox-azure-pricing-v0.4.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))


### Fixes

* **azure-pricing:** distinguish rate limits and execution deadlines from failed lookups ([#2878](https://github.com/sokolaidev/maf-extensions/issues/2878)) ([8780d90](https://github.com/sokolaidev/maf-extensions/commit/8780d9036597de9cca8b5c5d5a9eb31c69485607))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.2.2...maf-sandbox-azure-pricing-v0.3.0) (2026-11-15)


### Features

* **sandbox:** expose fixed result sentences on attached tools ([#2683](https://github.com/sokolaidev/maf-extensions/issues/2683)) ([822f8bf](https://github.com/sokolaidev/maf-extensions/commit/822f8bf4efdd3c7fbcb050db8a1b82c57fd4258a))


### Fixes

* **azure-pricing:** default an omitted price_type to Consumption ([#2759](https://github.com/sokolaidev/maf-extensions/issues/2759)) ([5ce3815](https://github.com/sokolaidev/maf-extensions/commit/5ce3815ea98b0216a03c2878cf4e0eaaaa0faafc))

## [0.2.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.2.1...maf-sandbox-azure-pricing-v0.2.2) (2026-11-10)


### Fixes

* **azure-pricing:** repeat each row's prices and checked units as trusted checked_prices beside the full untrusted report ([#2636](https://github.com/sokolaidev/maf-extensions/issues/2636)) ([a522d98](https://github.com/sokolaidev/maf-extensions/commit/a522d984d4c932edbea076c740da2736eade3ab7))

## [0.2.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.2.0...maf-sandbox-azure-pricing-v0.2.1) (2026-11-05)


### Fixes

* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))
* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.1.1...maf-sandbox-azure-pricing-v0.2.0) (2026-11-03)


### Features

* **azure-pricing:** include Global and billing-zone prices in regional queries ([#2420](https://github.com/sokolaidev/maf-extensions/issues/2420)) ([b7d2430](https://github.com/sokolaidev/maf-extensions/commit/b7d2430de4715176a42f3eb870155fa44adb1fdf))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-azure-pricing-v0.1.0...maf-sandbox-azure-pricing-v0.1.1) (2026-11-02)


### Fixes

* **azure-pricing:** explain price filters and identify rejected queries ([#2403](https://github.com/sokolaidev/maf-extensions/issues/2403)) ([265c58d](https://github.com/sokolaidev/maf-extensions/commit/265c58d39d7a01021e0172db1a12a91fbd7cbd92))

## 0.1.0 (2026-11-01)


### Features

* **azure-pricing:** query retail prices in disposable sandboxes ([#2331](https://github.com/sokolaidev/maf-extensions/issues/2331)) ([375a60a](https://github.com/sokolaidev/maf-extensions/commit/375a60ad7ad3f4c4379b4efe70cb02f266f276ff))
