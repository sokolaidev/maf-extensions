# Changelog

All notable changes to `maf-sandbox-acas` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this project has not yet reached a stable API, so every release before `1.0.0` may include breaking changes.

Releases up to and including `0.2.3` were published as **`maf-sandbox-aca`**, and the entries below name it as it was — their tags and compare links point at real history and are left as they were written. `maf-sandbox-aca` is not maintained past `0.2.3`; PyPI names cannot be reused, so the rename is a new distribution rather than a continuation of that one.

## [0.35.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.34.0...maf-sandbox-acas-v0.35.0) (2026-12-21)


### ⚠ BREAKING CHANGES

* **acas:** use Azure sandbox SDK 1.0.0b3 and require Python 3.13 or 3.14 ([#3595](https://github.com/sokolaidev/maf-extensions/issues/3595))

### Features

* **acas:** collect non-root guest outputs from writable working directories ([#3586](https://github.com/sokolaidev/maf-extensions/issues/3586)) ([21af878](https://github.com/sokolaidev/maf-extensions/commit/21af878fb677c984bb8258a630c214b170e687bb))
* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* **acas:** use Azure sandbox SDK 1.0.0b3 and require Python 3.13 or 3.14 ([#3595](https://github.com/sokolaidev/maf-extensions/issues/3595)) ([1b55c38](https://github.com/sokolaidev/maf-extensions/commit/1b55c388d235c062275f87fc9495447795eb79ff))
* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.34.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.33.0...maf-sandbox-acas-v0.34.0) (2026-12-15)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.33.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.32.3...maf-sandbox-acas-v0.33.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.32.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.32.2...maf-sandbox-acas-v0.32.3) (2026-11-20)


### Fixes

* admit the maf-sandbox 0.54 line in the ten dependents still capped below it ([#2713](https://github.com/sokolaidev/maf-extensions/issues/2713)) ([2d461f6](https://github.com/sokolaidev/maf-extensions/commit/2d461f6cee586245d98d6ebe6e714023680ab1fe))
* require maf-sandbox 0.54.0 in the packages that use it ([#2730](https://github.com/sokolaidev/maf-extensions/issues/2730)) ([7182993](https://github.com/sokolaidev/maf-extensions/commit/71829930236e8235dac89b0091517065014e3029))

## [0.32.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.32.1...maf-sandbox-acas-v0.32.2) (2026-11-04)


### Fixes

* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.32.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.32.0...maf-sandbox-acas-v0.32.1) (2026-10-29)


### Fixes

* require maf-sandbox 0.52.0 in the packages that use it ([#2278](https://github.com/sokolaidev/maf-extensions/issues/2278)) ([8f00f9d](https://github.com/sokolaidev/maf-extensions/commit/8f00f9df3baf5859ed032d8e7e7a75eb2a3bffdc))

## [0.32.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.31.1...maf-sandbox-acas-v0.32.0) (2026-10-28)


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.31.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.31.0...maf-sandbox-acas-v0.31.1) (2026-10-24)


### Fixes

* **acas:** release waiter contexts and patch tooling vulnerabilities ([#2141](https://github.com/sokolaidev/maf-extensions/issues/2141)) ([9301156](https://github.com/sokolaidev/maf-extensions/commit/9301156b1c669c18523654ecd5859269ef20adfa))

## [0.31.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.30.0...maf-sandbox-acas-v0.31.0) (2026-10-19)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))


### Fixes

* require maf-sandbox 0.51.0 in the packages that use it ([#2035](https://github.com/sokolaidev/maf-extensions/issues/2035)) ([a53ca06](https://github.com/sokolaidev/maf-extensions/commit/a53ca06dd391f42361b016f9764db3df124554c0))

## [0.30.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.29.2...maf-sandbox-acas-v0.30.0) (2026-10-14)


### Features

* support MAF 1.21 across sandbox and compaction packages ([#1900](https://github.com/sokolaidev/maf-extensions/issues/1900)) ([ff70c0d](https://github.com/sokolaidev/maf-extensions/commit/ff70c0da983032c8aa6efcdeaa4f586183ffddec))


### Fixes

* require maf-sandbox 0.50.0 in the dependents, and admit the 0.50 line ([#1926](https://github.com/sokolaidev/maf-extensions/issues/1926)) ([60be5e5](https://github.com/sokolaidev/maf-extensions/commit/60be5e5346122be47ce8ff80d6108c97b8102c78))

## [0.29.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.29.1...maf-sandbox-acas-v0.29.2) (2026-10-06)


### Fixes

* require maf-sandbox 0.48.0 in the dependents, and admit the 0.48 line ([#1747](https://github.com/sokolaidev/maf-extensions/issues/1747)) ([0926d2f](https://github.com/sokolaidev/maf-extensions/commit/0926d2f4a6944e2755a82ce187ef219ee227192b))

## [0.29.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.29.0...maf-sandbox-acas-v0.29.1) (2026-10-04)


### Fixes

* skip adoption cleanup for newly created ACAS sandboxes ([#1698](https://github.com/sokolaidev/maf-extensions/issues/1698)) ([485266f](https://github.com/sokolaidev/maf-extensions/commit/485266f5177e95670c3d26a2bb90822f1a20c5c3))

## [0.29.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.28.1...maf-sandbox-acas-v0.29.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* select backend-owned program channels and confirm host-tool delivery ([#1664](https://github.com/sokolaidev/maf-extensions/issues/1664))

### Features

* select backend-owned program channels and confirm host-tool delivery ([#1664](https://github.com/sokolaidev/maf-extensions/issues/1664)) ([5d09f66](https://github.com/sokolaidev/maf-extensions/commit/5d09f6670aeddc8569ad5ce79d8c2e7f2c17b7d5))

## [0.28.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.28.0...maf-sandbox-acas-v0.28.1) (2026-10-02)


### Fixes

* require maf-sandbox 0.46.0 in the dependents, and admit the 0.46 line ([#1619](https://github.com/sokolaidev/maf-extensions/issues/1619)) ([868fb2d](https://github.com/sokolaidev/maf-extensions/commit/868fb2d457409ccf099052333d473598db290f84))

## [0.28.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.27.2...maf-sandbox-acas-v0.28.0) (2026-09-28)


### Features

* **acas:** enforce HTTPS method rules with policy-safe reuse ([#1520](https://github.com/sokolaidev/maf-extensions/issues/1520)) ([20e359f](https://github.com/sokolaidev/maf-extensions/commit/20e359f82fb7c67bb7ad91c33fc876e7aea0c005))
* report configured ACAS identity and enforce its caller scope ([#1528](https://github.com/sokolaidev/maf-extensions/issues/1528)) ([ded5f75](https://github.com/sokolaidev/maf-extensions/commit/ded5f753367610bd38a410f402828aea7b9c3a38))

## [0.27.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.27.1...maf-sandbox-acas-v0.27.2) (2026-09-26)


### Fixes

* require maf-sandbox 0.44.0 in the dependents, and admit the 0.44 line ([#1489](https://github.com/sokolaidev/maf-extensions/issues/1489)) ([90e5f6f](https://github.com/sokolaidev/maf-extensions/commit/90e5f6f04f87b18799536401eaab8b2e676be2af))

## [0.27.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.27.0...maf-sandbox-acas-v0.27.1) (2026-09-24)


### Fixes

* require maf-sandbox 0.43.0 in the dependents, and admit the 0.43 line ([#1431](https://github.com/sokolaidev/maf-extensions/issues/1431)) ([3fb4272](https://github.com/sokolaidev/maf-extensions/commit/3fb4272bc047b35de34fd05e523d15ee7fb70be3))

## [0.27.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.26.1...maf-sandbox-acas-v0.27.0) (2026-09-22)


### ⚠ BREAKING CHANGES

* **acas:** create missing work directories with guest permissions ([#1379](https://github.com/sokolaidev/maf-extensions/issues/1379))

### Fixes

* **acas:** create missing work directories with guest permissions ([#1379](https://github.com/sokolaidev/maf-extensions/issues/1379)) ([8f62a15](https://github.com/sokolaidev/maf-extensions/commit/8f62a152ad52831b2e1507715fe71e05fb8c68ee))

## [0.26.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.26.0...maf-sandbox-acas-v0.26.1) (2026-09-21)


### Fixes

* require maf-sandbox 0.42.0 in the dependents, and admit the 0.42 line ([#1376](https://github.com/sokolaidev/maf-extensions/issues/1376)) ([68750a7](https://github.com/sokolaidev/maf-extensions/commit/68750a7a75039c93a9ff2816ac4caed69a61382d))


### Documentation

* clarify package setup, usage and limits ([#1370](https://github.com/sokolaidev/maf-extensions/issues/1370)) ([b0dd379](https://github.com/sokolaidev/maf-extensions/commit/b0dd3791cb18fab0b7c565e327ee872b4620c6f7))

## [0.26.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.25.0...maf-sandbox-acas-v0.26.0) (2026-09-19)


### ⚠ BREAKING CHANGES

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316))

### Features

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316)) ([a1a2dec](https://github.com/sokolaidev/maf-extensions/commit/a1a2dec8ff5bb936d4c044b666b74dd5dc4c9b1b))

## [0.25.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.24.0...maf-sandbox-acas-v0.25.0) (2026-09-15)


### ⚠ BREAKING CHANGES

* **acas:** keep file writes within guest authority ([#1266](https://github.com/sokolaidev/maf-extensions/issues/1266))

### Fixes

* **acas:** keep file writes within guest authority ([#1266](https://github.com/sokolaidev/maf-extensions/issues/1266)) ([babee55](https://github.com/sokolaidev/maf-extensions/commit/babee557229e5c632826606eebcc99478a1fc574))

## [0.24.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.23.1...maf-sandbox-acas-v0.24.0) (2026-09-14)


### ⚠ BREAKING CHANGES

* **acas:** select host credentials and report incomplete client shutdown ([#1225](https://github.com/sokolaidev/maf-extensions/issues/1225))
* **sandbox:** rename sandbox agent key to agent_id ([#1205](https://github.com/sokolaidev/maf-extensions/issues/1205))

### Features

* **acas:** select host credentials and report incomplete client shutdown ([#1225](https://github.com/sokolaidev/maf-extensions/issues/1225)) ([da40a37](https://github.com/sokolaidev/maf-extensions/commit/da40a37ba85d0a33690320836e7e0fb8aa6a6ba7))


### Fixes

* **acas:** preserve sandboxes when 429 Retry-After exceeds the exec deadline ([#1224](https://github.com/sokolaidev/maf-extensions/issues/1224)) ([301930a](https://github.com/sokolaidev/maf-extensions/commit/301930acd1bbd159542dedcf8b1d52b6e72ddf7f))
* **acas:** prevent eager task deadlocks and release timed-out waiters ([#1235](https://github.com/sokolaidev/maf-extensions/issues/1235)) ([ef65a43](https://github.com/sokolaidev/maf-extensions/commit/ef65a4339e84de3049e1491216389d949d824281))
* **acas:** require the tested b4 SDK preview ([#1216](https://github.com/sokolaidev/maf-extensions/issues/1216)) ([d7e59a7](https://github.com/sokolaidev/maf-extensions/commit/d7e59a7e9d889b2853d30a34c449812a445b267e))
* remove issue references from package summaries ([#1258](https://github.com/sokolaidev/maf-extensions/issues/1258)) ([c99ec84](https://github.com/sokolaidev/maf-extensions/commit/c99ec84cfb456cb4656611643bc8ad02e22ed807))
* **sandbox:** rename sandbox agent key to agent_id ([#1205](https://github.com/sokolaidev/maf-extensions/issues/1205)) ([975c134](https://github.com/sokolaidev/maf-extensions/commit/975c1349d02c4f3bab055892bbb90908734a82db))


### Documentation

* **acas:** state the measured native read confinement residual ([#1214](https://github.com/sokolaidev/maf-extensions/issues/1214)) ([e3bb05c](https://github.com/sokolaidev/maf-extensions/commit/e3bb05cbb125fe56500b23b7eae21c1778b79379))
* remove issue references from package descriptions ([#1257](https://github.com/sokolaidev/maf-extensions/issues/1257)) ([1f2d5a5](https://github.com/sokolaidev/maf-extensions/commit/1f2d5a59b2d3c41e2f07c492905b88ec9f493d33))
* **sandbox:** clarify trusted sandbox identity configuration ([#1243](https://github.com/sokolaidev/maf-extensions/issues/1243)) ([619f11e](https://github.com/sokolaidev/maf-extensions/commit/619f11e206c4e1f495bd8948776bf726aa6225b7))

## [0.23.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.23.0...maf-sandbox-acas-v0.23.1) (2026-09-12)

> **Added after the release.** No wheel for 0.23.0 reached PyPI, so this is the version that first carries everything in the 0.23.0 section below — including its breaking change. Those entries are left where release-please wrote them rather than copied up; this version's release notes on GitHub list them in full.

### Fixes

* require maf-sandbox 0.39.0 in the dependents, and admit the 0.39 line ([#1179](https://github.com/sokolaidev/maf-extensions/issues/1179)) ([8475d6b](https://github.com/sokolaidev/maf-extensions/commit/8475d6bb3fbd4166f8e062eecb9fa35bb9fb5910))

## [0.23.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.22.0...maf-sandbox-acas-v0.23.0) (2026-09-12)

> **Correction, added after the release.** **No wheel for this version reached PyPI.** The publish failed after release-please had already created the tag and the GitHub Release, both immutable here, so the number is spent. Everything listed below ships in the next published release of this package, cut as **0.23.1** in [#1186](https://github.com/sokolaidev/maf-extensions/pull/1186) — including the breaking change, which therefore reaches consumers under a patch version.
>
> The failing step was *The release's own packages install together*. `maf-sandbox-codeact` had already moved its core range onto the `maf-sandbox` 0.39 line while every other package in the suite still required `>=0.38.0,<0.39`, so the seven wheels this release built could not resolve into one environment. [#1179](https://github.com/sokolaidev/maf-extensions/pull/1179) unified the ranges, and merged after this release had already been cut.
>
> Left in place rather than deleted: the generated entries are the honest record of what release-please saw. They are accurate about what this repository released; they are wrong only about what the index carries.

### ⚠ BREAKING CHANGES

* **sandbox:** an egress method is an uppercase token, because no backend keeps its case ([#1151](https://github.com/sokolaidev/maf-extensions/issues/1151))

### Features

* **docker+wslc+acas:** a workload can ask for a sandbox per tool call, and all three backends serve one ([#1139](https://github.com/sokolaidev/maf-extensions/issues/1139)) ([e6cf30d](https://github.com/sokolaidev/maf-extensions/commit/e6cf30d8f85da4b01fdfcd455228b3cf0e2b8fee))


### Fixes

* **acas:** preserve captured exec output when scratch removal fails ([#1155](https://github.com/sokolaidev/maf-extensions/issues/1155)) ([31165d6](https://github.com/sokolaidev/maf-extensions/commit/31165d65bc22b84c8c31dfa6b857696c78943a31))
* **acas:** write_file runs as the guest wherever the data plane would act above it ([#1159](https://github.com/sokolaidev/maf-extensions/issues/1159)) ([e6ee100](https://github.com/sokolaidev/maf-extensions/commit/e6ee100dd6e4abc34d007de32d4717028869a167))
* **sandbox:** an egress method is an uppercase token, because no backend keeps its case ([#1151](https://github.com/sokolaidev/maf-extensions/issues/1151)) ([be86cbe](https://github.com/sokolaidev/maf-extensions/commit/be86cbec31e1e2a93a77ff65fa5760a13a8168fc))


### Documentation

* **acas:** write_file's residual has one reason left, and remove is not refused ([#1136](https://github.com/sokolaidev/maf-extensions/issues/1136)) ([058e6e4](https://github.com/sokolaidev/maf-extensions/commit/058e6e47d987d3a128042ebff5c02ba71b0d51d5))

## [0.22.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.21.0...maf-sandbox-acas-v0.22.0) (2026-09-11)


### ⚠ BREAKING CHANGES

* **sandbox:** preserve exec bytes and expose safe text views ([#1100](https://github.com/sokolaidev/maf-extensions/issues/1100))
* **sandbox:** dispose sandboxes by default and audit process cleanup ([#1091](https://github.com/sokolaidev/maf-extensions/issues/1091))
* **sandbox:** resolve workload paths against backend storage bases ([#1090](https://github.com/sokolaidev/maf-extensions/issues/1090))

### Features

* **sandbox:** dispose sandboxes by default and audit process cleanup ([#1091](https://github.com/sokolaidev/maf-extensions/issues/1091)) ([a11c06e](https://github.com/sokolaidev/maf-extensions/commit/a11c06e85c8114520e489ce3fce0c275c81840b8))
* **sandbox:** prepare working directories when acquiring sandboxes ([#1086](https://github.com/sokolaidev/maf-extensions/issues/1086)) ([e774a51](https://github.com/sokolaidev/maf-extensions/commit/e774a512c32097cfb3803660838545a2ecd64095))
* **sandbox:** preserve exec bytes and expose safe text views ([#1100](https://github.com/sokolaidev/maf-extensions/issues/1100)) ([69daefa](https://github.com/sokolaidev/maf-extensions/commit/69daefaff889f3a31049cdf9dcf6c707fa5ef39a))
* **sandbox:** resolve workload paths against backend storage bases ([#1090](https://github.com/sokolaidev/maf-extensions/issues/1090)) ([1d93a39](https://github.com/sokolaidev/maf-extensions/commit/1d93a39e2dc30a7f6ddc5dba17a4a4fc201ff9e9))


### Fixes

* **acas:** refuse reclamation without safe ancestor ownership ([#1088](https://github.com/sokolaidev/maf-extensions/issues/1088)) ([0a80a1e](https://github.com/sokolaidev/maf-extensions/commit/0a80a1e470b7dcd0934490e9233d6a31a767831a))
* **acas:** refuse reuse under a changed egress policy ([#1102](https://github.com/sokolaidev/maf-extensions/issues/1102)) ([264d79d](https://github.com/sokolaidev/maf-extensions/commit/264d79d529cb55c16916ac665c8bf034c3f4d871))
* **sandbox:** refuse missing sandbox commands during acquisition ([#1089](https://github.com/sokolaidev/maf-extensions/issues/1089)) ([80f0a16](https://github.com/sokolaidev/maf-extensions/commit/80f0a16d01cd732a0f100f694efa66af893c31cd))

## [0.21.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.20.0...maf-sandbox-acas-v0.21.0) (2026-09-10)


### ⚠ BREAKING CHANGES

* target cleanup and retries at the physical sandbox instance ([#1060](https://github.com/sokolaidev/maf-extensions/issues/1060))
* **sandbox:** clean unfamiliar sandbox instances before serving calls ([#1045](https://github.com/sokolaidev/maf-extensions/issues/1045))

### Features

* **acas:** recover sandboxes whose auto-delete policy was never installed ([#1022](https://github.com/sokolaidev/maf-extensions/issues/1022)) ([306b574](https://github.com/sokolaidev/maf-extensions/commit/306b57458ef8e556689bad16d996856a367583e4))
* accept method-scoped egress policies and refuse unsupported backends ([#1063](https://github.com/sokolaidev/maf-extensions/issues/1063)) ([39fd53b](https://github.com/sokolaidev/maf-extensions/commit/39fd53b457a301d59a646d815e717b8e61b6d698))
* **sandbox:** clean unfamiliar sandbox instances before serving calls ([#1045](https://github.com/sokolaidev/maf-extensions/issues/1045)) ([333e6f9](https://github.com/sokolaidev/maf-extensions/commit/333e6f9e1267f3ec53f3b61477b9ea745827528a))
* target cleanup and retries at the physical sandbox instance ([#1060](https://github.com/sokolaidev/maf-extensions/issues/1060)) ([50a123f](https://github.com/sokolaidev/maf-extensions/commit/50a123f15b0e1e358a9c5d191aafb56ac6a5dcf6))


### Fixes

* **acas:** accept registry tokens and reject duplicate image references ([#1056](https://github.com/sokolaidev/maf-extensions/issues/1056)) ([7d94059](https://github.com/sokolaidev/maf-extensions/commit/7d940593b18f2a9706b303f3b12aa9b199830809))
* **acas:** keep file removals within guest authority ([#1029](https://github.com/sokolaidev/maf-extensions/issues/1029)) ([eb41202](https://github.com/sokolaidev/maf-extensions/commit/eb41202392db4969b5c5982f5e6bf602be193cd9))
* **acas:** recognize lifecycle metadata when recovering auto-delete ([#1038](https://github.com/sokolaidev/maf-extensions/issues/1038)) ([1af2fc1](https://github.com/sokolaidev/maf-extensions/commit/1af2fc1c8a66cfb61a9250a2b86a77e19d4caa35))
* **acas:** retry cached capability refusals after 60 seconds ([#1050](https://github.com/sokolaidev/maf-extensions/issues/1050)) ([33694b4](https://github.com/sokolaidev/maf-extensions/commit/33694b403e3c03cb7da0a3036a566436dca9b4b9))
* **acas:** stop repeated creates after an inconclusive image probe ([#1049](https://github.com/sokolaidev/maf-extensions/issues/1049)) ([3bb6d8a](https://github.com/sokolaidev/maf-extensions/commit/3bb6d8a6b1744c8a22afff4f78ca844857cd97f4))

## [0.20.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.19.0...maf-sandbox-acas-v0.20.0) (2026-09-08)


### ⚠ BREAKING CHANGES

* **sandbox:** a call leaves nothing behind by default ([#999](https://github.com/sokolaidev/maf-extensions/issues/999))

### Features

* **sandbox:** a call leaves nothing behind by default ([#999](https://github.com/sokolaidev/maf-extensions/issues/999)) ([e0ad6b9](https://github.com/sokolaidev/maf-extensions/commit/e0ad6b9c0a8516477d9f7b99afdb7724cd72677c))


### Fixes

* require maf-sandbox 0.36.0 in the dependents, and admit the 0.36 line ([#1018](https://github.com/sokolaidev/maf-extensions/issues/1018)) ([d58e1ac](https://github.com/sokolaidev/maf-extensions/commit/d58e1ac02d0372e356cf00dbce5fe59c38b35324))

## [0.19.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.18.1...maf-sandbox-acas-v0.19.0) (2026-09-07)


### Features

* acas and wslc declare the POSIX guest they hand out ([#588](https://github.com/sokolaidev/maf-extensions/issues/588)) ([#946](https://github.com/sokolaidev/maf-extensions/issues/946)) ([4109b18](https://github.com/sokolaidev/maf-extensions/commit/4109b188e8eac21e24d1496e88d65ffb07eda97a))


### Fixes

* **acas:** a non-root image is refused FILES_DELETE too, because the delete acts as the host and its check is not held ([#962](https://github.com/sokolaidev/maf-extensions/issues/962)) ([b473bb8](https://github.com/sokolaidev/maf-extensions/commit/b473bb89803286c12534e066727b487e07f5d3d4))
* require maf-sandbox 0.35.0 in the packages that use it ([#991](https://github.com/sokolaidev/maf-extensions/issues/991)) ([a0a063e](https://github.com/sokolaidev/maf-extensions/commit/a0a063e2a459d3dbe1599703d5d410410488d032))

## [0.18.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.18.0...maf-sandbox-acas-v0.18.1) (2026-09-06)


### Fixes

* admit maf-sandbox 0.35 in the dependents' range, and require 0.34 in the samples ([#930](https://github.com/sokolaidev/maf-extensions/issues/930)) ([4293f12](https://github.com/sokolaidev/maf-extensions/commit/4293f1224533f5074eb204321af6824b03268691))

## [0.18.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.17.1...maf-sandbox-acas-v0.18.0) (2026-09-05)


### ⚠ BREAKING CHANGES

* require maf-sandbox 0.33.0 in the dependents and 0.33 in the samples, and do not admit 0.34 ([#909](https://github.com/sokolaidev/maf-extensions/issues/909))

### Features

* require maf-sandbox 0.33.0 in the dependents and 0.33 in the samples, and do not admit 0.34 ([#909](https://github.com/sokolaidev/maf-extensions/issues/909)) ([51fb831](https://github.com/sokolaidev/maf-extensions/commit/51fb831f7560f08571c8279e6259badc3cfe0675))

## [0.17.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.17.0...maf-sandbox-acas-v0.17.1) (2026-09-04)


### Fixes

* admit maf-sandbox 0.32 in the backends' range ([#880](https://github.com/sokolaidev/maf-extensions/issues/880)) ([fe9f543](https://github.com/sokolaidev/maf-extensions/commit/fe9f543d7cf31e7475178935e97f11557c869155))

## [0.17.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.16.0...maf-sandbox-acas-v0.17.0) (2026-09-02)


### ⚠ BREAKING CHANGES

* require maf-sandbox 0.30.0 in the dependents and 0.29 in the samples, and admit 0.31 ([#789](https://github.com/sokolaidev/maf-extensions/issues/789))

### Features

* require maf-sandbox 0.30.0 in the dependents and 0.29 in the samples, and admit 0.31 ([#789](https://github.com/sokolaidev/maf-extensions/issues/789)) ([670a005](https://github.com/sokolaidev/maf-extensions/commit/670a0055f180c83aae50179055dd84b01bbca0f5))

## [0.16.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.15.1...maf-sandbox-acas-v0.16.0) (2026-09-01)


### Features

* acas and docker use core's bundles for confinement ([#790](https://github.com/sokolaidev/maf-extensions/issues/790)) ([d0ca685](https://github.com/sokolaidev/maf-extensions/commit/d0ca68589f8f73dc4e88b72dc4a9bb0104631bfa))

## [0.15.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.15.0...maf-sandbox-acas-v0.15.1) (2026-09-01)


### Fixes

* acas and docker leave the deprecated confinement spellings, so a core release can remove them ([#781](https://github.com/sokolaidev/maf-extensions/issues/781)) ([3327de9](https://github.com/sokolaidev/maf-extensions/commit/3327de9d5dc0d0a019c71d878a80a86b806d1dcf))
* every dependent admits maf-sandbox 0.29, and the samples floor on 0.28 ([#779](https://github.com/sokolaidev/maf-extensions/issues/779)) ([71c917a](https://github.com/sokolaidev/maf-extensions/commit/71c917a8d7ae9e253a30cb38e2fb25c393332fc1))

## [0.15.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.14.0...maf-sandbox-acas-v0.15.0) (2026-08-29)


### ⚠ BREAKING CHANGES

* **sandbox:** a backend's four optional declarations become one BackendDeclarations ([#737](https://github.com/sokolaidev/maf-extensions/issues/737))
* a scope purge reports what it could not delete ([#681](https://github.com/sokolaidev/maf-extensions/issues/681))

### Features

* a scope purge reports what it could not delete ([#681](https://github.com/sokolaidev/maf-extensions/issues/681)) ([739481d](https://github.com/sokolaidev/maf-extensions/commit/739481df3b7903c7f0015fee81282027666bc1ba))
* **sandbox-acas:** adding file deletion capability ([#709](https://github.com/sokolaidev/maf-extensions/issues/709)) ([c61efb7](https://github.com/sokolaidev/maf-extensions/commit/c61efb7ebbf487b1af6e49c33f50c8f8cb612a83))
* **sandbox:** a backend's four optional declarations become one BackendDeclarations ([#737](https://github.com/sokolaidev/maf-extensions/issues/737)) ([934c7e4](https://github.com/sokolaidev/maf-extensions/commit/934c7e48bc7731eb2b67ca81f5c6cae46c262467))


### Fixes

* **acas:** refuse a non-root image for FILES_OUT and HOST_TOOLS, warn for EXEC ([#724](https://github.com/sokolaidev/maf-extensions/issues/724)) ([d9f4ffa](https://github.com/sokolaidev/maf-extensions/commit/d9f4ffa35b78cca52511ae65dde21835513f0f2f))
* admit maf-sandbox 0.27 in the dependents' range, and require 0.26 in the samples ([#748](https://github.com/sokolaidev/maf-extensions/issues/748)) ([f905461](https://github.com/sokolaidev/maf-extensions/commit/f9054614f061ffacf53abbbc174501f2d5be5a74))
* require maf-sandbox 0.27.0 in the dependents and 0.27 in the samples, and admit 0.28 ([#751](https://github.com/sokolaidev/maf-extensions/issues/751)) ([49d2a75](https://github.com/sokolaidev/maf-extensions/commit/49d2a758f60f3ffd503e5a94ea2b082c4d36ce9e))
* **sandbox-acas:** reclaim removes through the data plane ([#707](https://github.com/sokolaidev/maf-extensions/issues/707)) ([96c7e4e](https://github.com/sokolaidev/maf-extensions/commit/96c7e4eb6d268048eb39ebe69486350c6e7c256c))


### Documentation

* **sandbox:** confinement is the file name check and the filesystem path check, and "walk" is retired ([#740](https://github.com/sokolaidev/maf-extensions/issues/740)) ([52ead17](https://github.com/sokolaidev/maf-extensions/commit/52ead1719d3cb523ce67ef58f38115b558a830e8))

## [0.14.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.13.1...maf-sandbox-acas-v0.14.0) (2026-08-26)


### ⚠ BREAKING CHANGES

* **sandbox:** a failed delete comes back as a code ([#678](https://github.com/sokolaidev/maf-extensions/issues/678))

### Features

* **sandbox:** a failed delete comes back as a code ([#678](https://github.com/sokolaidev/maf-extensions/issues/678)) ([3b14292](https://github.com/sokolaidev/maf-extensions/commit/3b14292c96508e89c182cd760070009f2262867b))


### Fixes

* require maf-sandbox 0.25.0 in the dependents and 0.25 in the samples, and admit 0.26 ([#690](https://github.com/sokolaidev/maf-extensions/issues/690)) ([07f4a03](https://github.com/sokolaidev/maf-extensions/commit/07f4a0316acc74b0dc9a71f15dc4b9be943922bd))

## [0.13.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.13.0...maf-sandbox-acas-v0.13.1) (2026-08-25)


### Fixes

* require maf-sandbox 0.24.0 in the dependents and 0.24 in the samples, and admit 0.25 ([#665](https://github.com/sokolaidev/maf-extensions/issues/665)) ([b410d73](https://github.com/sokolaidev/maf-extensions/commit/b410d73ac866f2abd19cf3e550f60f26920d5344))

## [0.13.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.12.2...maf-sandbox-acas-v0.13.0) (2026-08-24)


### ⚠ BREAKING CHANGES

* every backend serves reclaim, so a call's directory goes away without a shell ([#609](https://github.com/sokolaidev/maf-extensions/issues/609))

### Features

* every backend serves reclaim, so a call's directory goes away without a shell ([#609](https://github.com/sokolaidev/maf-extensions/issues/609)) ([6fcfcf6](https://github.com/sokolaidev/maf-extensions/commit/6fcfcf6259874bbcb4f02ac23bddcc92ae6d8550))


### Fixes

* require maf-sandbox 0.22.0 in the dependents and 0.22 in the samples, and admit 0.23 ([#619](https://github.com/sokolaidev/maf-extensions/issues/619)) ([d8e122a](https://github.com/sokolaidev/maf-extensions/commit/d8e122a8f67e710704a4ffa0c11fdbebdaefb84e))
* require maf-sandbox 0.23.1 in the dependents and 0.23 in the samples, and admit 0.24 ([#652](https://github.com/sokolaidev/maf-extensions/issues/652)) ([f03d7f0](https://github.com/sokolaidev/maf-extensions/commit/f03d7f06d48a44079bc53d57337b06c5440870ae))

## [0.12.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.12.1...maf-sandbox-acas-v0.12.2) (2026-08-23)


### Fixes

* require maf-sandbox 0.21.0 in the dependents and 0.21 in the samples, and admit 0.22 ([#596](https://github.com/sokolaidev/maf-extensions/issues/596)) ([1028a57](https://github.com/sokolaidev/maf-extensions/commit/1028a57e16d2fe5cb3aa0b3b948680e52fce90c3))

## [0.12.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.12.0...maf-sandbox-acas-v0.12.1) (2026-08-22)


### Fixes

* require maf-sandbox 0.20.0 in the dependents and 0.20 in the samples, and admit 0.21 ([#564](https://github.com/sokolaidev/maf-extensions/issues/564)) ([727af26](https://github.com/sokolaidev/maf-extensions/commit/727af26c6db27a0de11a901d531f7183fda8426d))

## [0.12.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.11.0...maf-sandbox-acas-v0.12.0) (2026-08-21)


### ⚠ BREAKING CHANGES

* backends declare egress_modes and kinds run a chosen egress mode ([#530](https://github.com/sokolaidev/maf-extensions/issues/530))

### Features

* backends declare egress_modes and kinds run a chosen egress mode ([#530](https://github.com/sokolaidev/maf-extensions/issues/530)) ([cc9a85f](https://github.com/sokolaidev/maf-extensions/commit/cc9a85f3155235e7a73fb5a14fcc79b696d37bd5))
* **backends:** answer run_code on every shipped backend ([#531](https://github.com/sokolaidev/maf-extensions/issues/531)) ([7bf3cd2](https://github.com/sokolaidev/maf-extensions/commit/7bf3cd2048b7c6f41d2b1b14c79f52753f3c1db8))


### Fixes

* require maf-sandbox 0.19.0 in the dependents and 0.19 in the samples, and admit 0.20 ([#540](https://github.com/sokolaidev/maf-extensions/issues/540)) ([ae825c2](https://github.com/sokolaidev/maf-extensions/commit/ae825c2c8fd5e105402470c788b24371a77efa7c))

## [0.11.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.10.1...maf-sandbox-acas-v0.11.0) (2026-08-20)


### ⚠ BREAKING CHANGES

* Sandbox.write_file now requires the keyword-only working_directory argument and refuses paths that escape it, pass through symlinked parents, target symlinks, or name the working directory itself.

### Features

* require a working directory for write_file and refuse paths that escape it ([#488](https://github.com/sokolaidev/maf-extensions/issues/488)) ([49795fa](https://github.com/sokolaidev/maf-extensions/commit/49795fa78a968451eef55fe27cd8784106f4ccc3))


### Fixes

* require maf-sandbox 0.18.0 in the dependents and 0.18 in the samples, and admit 0.19 ([#494](https://github.com/sokolaidev/maf-extensions/issues/494)) ([dd12d77](https://github.com/sokolaidev/maf-extensions/commit/dd12d7745b526052268b2124803e549b1e8c3d7f))

## [0.10.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.10.0...maf-sandbox-acas-v0.10.1) (2026-08-19)


### Fixes

* **acas:** refuse a directory without recursive — the service accepted an empty one ([#474](https://github.com/sokolaidev/maf-extensions/issues/474)) ([0587fcd](https://github.com/sokolaidev/maf-extensions/commit/0587fcda00f75b134bb33bbe730db11c05994a16))

## [0.10.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.9.0...maf-sandbox-acas-v0.10.0) (2026-08-19)


### ⚠ BREAKING CHANGES

* **protocol:** `Sandbox` gains `remove(path, *, working_directory, recursive=False)`. An implementation that does not define it no longer satisfies the protocol. Backends that cannot confine a removal should raise `NotImplementedError` and not declare `Capability.FILES_DELETE`, as `maf-sandbox-wslc` does.

### Features

* **acas:** a bare image name boots what the service prebuilt, so a host imports nothing ([#424](https://github.com/sokolaidev/maf-extensions/issues/424)) ([f921132](https://github.com/sokolaidev/maf-extensions/commit/f921132da1beab8a246fa62d23de1c92b73a4a00))
* **protocol:** a sandbox can be asked to delete what a workload put there ([#452](https://github.com/sokolaidev/maf-extensions/issues/452)) ([2453820](https://github.com/sokolaidev/maf-extensions/commit/245382036ba1e2ddc18dea79b8e97d2cfb561935))
* **sandbox:** probes for every capability a backend claims, and CI that enumerates backends rather than listing them ([#462](https://github.com/sokolaidev/maf-extensions/issues/462)) ([f0915c7](https://github.com/sokolaidev/maf-extensions/commit/f0915c71819c729cd33aa130749fffc8d69fa377))


### Fixes

* require maf-sandbox 0.17.0 in the dependents and 0.17 in the samples, and admit 0.18 ([#472](https://github.com/sokolaidev/maf-extensions/issues/472)) ([dffd936](https://github.com/sokolaidev/maf-extensions/commit/dffd936ed3cb3c6a49d1dce0776ba321ee4d1dda))

## [0.9.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.8.3...maf-sandbox-acas-v0.9.0) (2026-08-17)


### Features

* **acas:** declare HOST_TOOLS, so a kind wiring a host-tool registry attaches here too ([#418](https://github.com/sokolaidev/maf-extensions/issues/418)) ([b8b90e0](https://github.com/sokolaidev/maf-extensions/commit/b8b90e0e09a16afb25d4da13d8038c0b7d7b2338))
* **backends:** each backend exports the name `selected=` matches on ([#414](https://github.com/sokolaidev/maf-extensions/issues/414)) ([672c9b2](https://github.com/sokolaidev/maf-extensions/commit/672c9b2fcdf7b94fd0c37d7c225f66b909a259a1))


### Bug Fixes

* require maf-sandbox 0.16.0 in the dependents and 0.16 in the samples, and admit 0.17 ([#386](https://github.com/sokolaidev/maf-extensions/issues/386)) ([7133401](https://github.com/sokolaidev/maf-extensions/commit/713340192dbc710c9c18f498a6615fc401332682))

## [0.8.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.8.2...maf-sandbox-acas-v0.8.3) (2026-08-16)


### Bug Fixes

* admit maf-sandbox 0.16 in the dependents' range ([#358](https://github.com/sokolaidev/maf-extensions/issues/358)) ([0851c47](https://github.com/sokolaidev/maf-extensions/commit/0851c472294210956a53a670a5f324434d32bcd1))

## [0.8.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.8.1...maf-sandbox-acas-v0.8.2) (2026-08-14)


### Bug Fixes

* admit maf-sandbox 0.15 in the dependents' range ([#335](https://github.com/sokolaidev/maf-extensions/issues/335)) ([fc2ad7c](https://github.com/sokolaidev/maf-extensions/commit/fc2ad7c4f24edaa1a4b1c4501056195525de41b5))

## [0.8.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.8.0...maf-sandbox-acas-v0.8.1) (2026-08-14)


### Bug Fixes

* admit maf-sandbox 0.14 in the dependents' range ([#316](https://github.com/sokolaidev/maf-extensions/issues/316)) ([c3777f0](https://github.com/sokolaidev/maf-extensions/commit/c3777f079ada6d6ee11502170e383513d54c6972))

## [0.8.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.7.1...maf-sandbox-acas-v0.8.0) (2026-08-14)


### Features

* consolidate every work_dir onto /maf-sandbox/work ([#267](https://github.com/sokolaidev/maf-extensions/issues/267)) ([0f5c6c2](https://github.com/sokolaidev/maf-extensions/commit/0f5c6c2a91e611fbf58927618f848887cb2bc683))


### Bug Fixes

* require maf-sandbox 0.12.0 and admit 0.13 in the dependents' range ([#252](https://github.com/sokolaidev/maf-extensions/issues/252)) ([fb92562](https://github.com/sokolaidev/maf-extensions/commit/fb925620a4d6ad844512f34444bfafe04e81e827))

## [0.7.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.7.0...maf-sandbox-acas-v0.7.1) (2026-08-12)


### Bug Fixes

* require maf-sandbox 0.11.0 and admit 0.12 in the dependents' range ([#244](https://github.com/sokolaidev/maf-extensions/issues/244)) ([0968308](https://github.com/sokolaidev/maf-extensions/commit/096830831e4a5b0742206cdff8869ab0f3e4694c))

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.6.4...maf-sandbox-acas-v0.7.0) (2026-08-12)


### Features

* name a symlink in the protocol, and hold every FILES_OUT backend to one conformance suite ([#215](https://github.com/sokolaidev/maf-extensions/issues/215)) ([051c4c2](https://github.com/sokolaidev/maf-extensions/commit/051c4c2a906dcca4f5bd45654834061befc71308))


### Bug Fixes

* require maf-sandbox 0.10.0 and admit 0.11 in the dependents' range ([#231](https://github.com/sokolaidev/maf-extensions/issues/231)) ([353c1b3](https://github.com/sokolaidev/maf-extensions/commit/353c1b34f8c2d1d8f5f32dfa260913c27d50ab60))

## [0.6.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.6.3...maf-sandbox-acas-v0.6.4) (2026-08-12)


### Bug Fixes

* admit maf-sandbox 0.10 in the dependents' range ([#219](https://github.com/sokolaidev/maf-extensions/issues/219)) ([f0b3f94](https://github.com/sokolaidev/maf-extensions/commit/f0b3f942f132cefeb35e4b2d90b98765d2905ffc))

## [0.6.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.6.2...maf-sandbox-acas-v0.6.3) (2026-08-11)


### Bug Fixes

* require maf-sandbox 0.8.0 and admit 0.9 in the dependents' range ([#194](https://github.com/sokolaidev/maf-extensions/issues/194)) ([cedc67c](https://github.com/sokolaidev/maf-extensions/commit/cedc67c504ec7785543222120ed08a56ad28062d))

## [0.6.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.6.1...maf-sandbox-acas-v0.6.2) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.8 in the dependents' range ([#179](https://github.com/sokolaidev/maf-extensions/issues/179)) ([8918fe8](https://github.com/sokolaidev/maf-extensions/commit/8918fe8dec6e7f076d448ae521c8a07634f5aa02))

## [0.6.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.6.0...maf-sandbox-acas-v0.6.1) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.7 in the dependents' range ([#157](https://github.com/sokolaidev/maf-extensions/issues/157)) ([cb4d296](https://github.com/sokolaidev/maf-extensions/commit/cb4d296aa9b5af26a207f16632b63ec6640bbace))
* require maf-sandbox 0.7.0 in the packages that use it ([#170](https://github.com/sokolaidev/maf-extensions/issues/170)) ([4236d7c](https://github.com/sokolaidev/maf-extensions/commit/4236d7c9ab7086f7f0a4fa59771eb9d61f6eb04e))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.5.0...maf-sandbox-acas-v0.6.0) (2026-08-11)


### Features

* ACAS reads artifacts out, refusing symlinks the SDK cannot even see ([#139](https://github.com/sokolaidev/maf-extensions/issues/139)) ([e989721](https://github.com/sokolaidev/maf-extensions/commit/e989721a538a85a56b17129d761b6d5092d261a5))


### Documentation

* stop claiming a regularity guarantee ACAS cannot keep ([#147](https://github.com/sokolaidev/maf-extensions/issues/147)) ([e328daf](https://github.com/sokolaidev/maf-extensions/commit/e328dafe513047e6d68de9542754562dff9e3601))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.4.0...maf-sandbox-acas-v0.5.0) (2026-08-10)


### ⚠ BREAKING CHANGES

* replace deployed with a minimum-isolation floor, and match declared capabilities ([#96](https://github.com/sokolaidev/maf-extensions/issues/96))

### Features

* replace deployed with a minimum-isolation floor, and match declared capabilities ([#96](https://github.com/sokolaidev/maf-extensions/issues/96)) ([b5990ee](https://github.com/sokolaidev/maf-extensions/commit/b5990ee492bca09a0e267172216c087be1db647a))


### Bug Fixes

* admit maf-sandbox 0.4.0 in the dependents' range ([#92](https://github.com/sokolaidev/maf-extensions/issues/92)) ([101dccb](https://github.com/sokolaidev/maf-extensions/commit/101dccbcf4178d7155d646361d1ea3422cac6f7f))
* require maf-sandbox 0.5.0 in the packages that use it ([#102](https://github.com/sokolaidev/maf-extensions/issues/102)) ([cd19b00](https://github.com/sokolaidev/maf-extensions/commit/cd19b0051254e32683dfa07580506e44fb71f41a))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.3.2...maf-sandbox-acas-v0.4.0) (2026-08-09)


### ⚠ BREAKING CHANGES

* a sandbox belongs to (key, kind) — two kinds on one agent never share one ([#87](https://github.com/sokolaidev/maf-extensions/issues/87))

### Bug Fixes

* a sandbox belongs to (key, kind) — two kinds on one agent never share one ([#87](https://github.com/sokolaidev/maf-extensions/issues/87)) ([fa321cf](https://github.com/sokolaidev/maf-extensions/commit/fa321cf53f643f9e30df910fc8e46c6a938d6605))

## [0.3.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.3.1...maf-sandbox-acas-v0.3.2) (2026-08-09)


### Documentation

* ship the bicep-sandbox image and the commands that deploy it ([#82](https://github.com/sokolaidev/maf-extensions/issues/82)) ([5fa8829](https://github.com/sokolaidev/maf-extensions/commit/5fa88294a8e74b6eba7f1c9d061acd821d559887))

## [0.3.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.3.0...maf-sandbox-acas-v0.3.1) (2026-08-09)


### Bug Fixes

* admit maf-sandbox 0.3.0 in the dependents' range ([#78](https://github.com/sokolaidev/maf-extensions/issues/78)) ([89ccab0](https://github.com/sokolaidev/maf-extensions/commit/89ccab01cb4485f8d13ed1b75ae46b074f2afff2))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-acas-v0.2.3...maf-sandbox-acas-v0.3.0) (2026-08-09)


### ⚠ BREAKING CHANGES

* rename maf-sandbox-aca to maf-sandbox-acas ([#73](https://github.com/sokolaidev/maf-extensions/issues/73))

### Features

* rename maf-sandbox-aca to maf-sandbox-acas ([#73](https://github.com/sokolaidev/maf-extensions/issues/73)) ([c1f3395](https://github.com/sokolaidev/maf-extensions/commit/c1f3395e6be0c050e65365bdfdf1a65a22bac442))

## [0.2.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-aca-v0.2.2...maf-sandbox-aca-v0.2.3) (2026-08-09)


### Documentation

* **aca:** call the ACA sandbox a sandbox, not a VM ([#71](https://github.com/sokolaidev/maf-extensions/issues/71)) ([5ca6adf](https://github.com/sokolaidev/maf-extensions/commit/5ca6adfe4882b0cc1422fbda95c5a1948dd46449))
* **aca:** point this package at maf-sandbox-acas ([#74](https://github.com/sokolaidev/maf-extensions/issues/74)) ([c785246](https://github.com/sokolaidev/maf-extensions/commit/c78524621c5049a18a14376fb15430a746b0f880))

## [0.2.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-aca-v0.2.1...maf-sandbox-aca-v0.2.2) (2026-08-09)


### Bug Fixes

* **aca:** stop two concurrent calls for one key from creating two sandboxes ([#58](https://github.com/sokolaidev/maf-extensions/issues/58)) ([b3641ea](https://github.com/sokolaidev/maf-extensions/commit/b3641ea299e9805039cdbad3b3ab4745a6d40f39))

## [0.2.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-aca-v0.2.0...maf-sandbox-aca-v0.2.1) (2026-08-08)


### Documentation

* stop naming the current version in the experimental notices ([#52](https://github.com/sokolaidev/maf-extensions/issues/52)) ([a358066](https://github.com/sokolaidev/maf-extensions/commit/a35806659b5da63b144e111e2d5e8023f0e00adc))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-aca-v0.1.1...maf-sandbox-aca-v0.2.0) (2026-08-08)


### ⚠ BREAKING CHANGES

* backends declare what egress they can enforce, and a workload refuses one that cannot ([#40](https://github.com/sokolaidev/maf-extensions/issues/40))

### Features

* backends declare what egress they can enforce, and a workload refuses one that cannot ([#40](https://github.com/sokolaidev/maf-extensions/issues/40)) ([4310250](https://github.com/sokolaidev/maf-extensions/commit/43102501bae173710fedddbb1ea7ab5a27e2def4))


### Bug Fixes

* admit the maf-sandbox version being released, so the release can build ([#46](https://github.com/sokolaidev/maf-extensions/issues/46)) ([bee6930](https://github.com/sokolaidev/maf-extensions/commit/bee69302aadb1608f9e640c891edc43ce7f94531))
* require the maf-sandbox that has the API these packages use ([#47](https://github.com/sokolaidev/maf-extensions/issues/47)) ([63f6677](https://github.com/sokolaidev/maf-extensions/commit/63f667795b23033748f88d75bd903462c65a383d))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-aca-v0.1.0...maf-sandbox-aca-v0.1.1) (2026-08-08)


### Documentation

* add a samples/ tree, starting with a one-turn Bicep validation agent ([#19](https://github.com/sokolaidev/maf-extensions/issues/19)) ([c2fa24d](https://github.com/sokolaidev/maf-extensions/commit/c2fa24d55b2e35b80ae027d6959067c6ebec1224))

## [0.1.0] - 2026-08-07

Initial extraction. `maf-sandbox-aca` was split out of a production agent application's Azure Container Apps Sandboxes module as the backend implementing `maf_sandbox.SandboxBackend`: VM isolation, Deny-default egress with a per-spec allowlist, no ambient identity inside the sandbox, and label-based multi-replica-safe purge. `azure-containerapps-sandbox` becomes a hard dependency in this release — the previous `[aca]` extra is retired, and a host's optionality now lives at its own `bicep-sandbox` extra instead. This release also adds the publish-ready packaging metadata (license, classifiers, authors, self-contained tool configs) and the import-time experimental notice — no behavioral change to the backend itself.
