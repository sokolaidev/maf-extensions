# Changelog

All notable changes to `maf-sandbox-bicep` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this project has not yet reached a stable API, so every release before `1.0.0` may include breaking changes.

## [0.30.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.29.0...maf-sandbox-bicep-v0.30.0) (2026-12-21)


### Features

* **bicep:** refresh the packaged diagnostic catalog ([#3628](https://github.com/sokolaidev/maf-extensions/issues/3628)) ([0abf75f](https://github.com/sokolaidev/maf-extensions/commit/0abf75f927ce3f889bd54e3e6bde684c3d45c452))
* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.29.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.28.1...maf-sandbox-bicep-v0.29.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.28.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.28.0...maf-sandbox-bicep-v0.28.1) (2026-12-05)


### Fixes

* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.28.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.27.0...maf-sandbox-bicep-v0.28.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.27.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.26.1...maf-sandbox-bicep-v0.27.0) (2026-11-20)


### Features

* **sandbox:** expose fixed result sentences on attached tools ([#2683](https://github.com/sokolaidev/maf-extensions/issues/2683)) ([822f8bf](https://github.com/sokolaidev/maf-extensions/commit/822f8bf4efdd3c7fbcb050db8a1b82c57fd4258a))


### Fixes

* preserve sandbox diagnostics with FIDES quarantine disabled ([#2668](https://github.com/sokolaidev/maf-extensions/issues/2668)) ([ed3cede](https://github.com/sokolaidev/maf-extensions/commit/ed3ceded1c2de309ed4d707f396f90906cec20a7))

## [0.26.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.26.0...maf-sandbox-bicep-v0.26.1) (2026-11-08)


### Fixes

* **bicep:** isolate compiler locale settings and remove runtime curl ([#2570](https://github.com/sokolaidev/maf-extensions/issues/2570)) ([b194477](https://github.com/sokolaidev/maf-extensions/commit/b19447782ece2270d79a9db4862693b80c1db8a0))

## [0.26.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.25.1...maf-sandbox-bicep-v0.26.0) (2026-11-07)


### Features

* **bicep:** recognize Bicep 0.49.2 diagnostics and update PowerShell guidance ([#2524](https://github.com/sokolaidev/maf-extensions/issues/2524)) ([1c767f2](https://github.com/sokolaidev/maf-extensions/commit/1c767f283c9980f8f3b7b726172bc6f212571bf2))

## [0.25.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.25.0...maf-sandbox-bicep-v0.25.1) (2026-11-05)


### Fixes

* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))
* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.25.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.24.0...maf-sandbox-bicep-v0.25.0) (2026-10-29)


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.24.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.23.0...maf-sandbox-bicep-v0.24.0) (2026-10-18)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))

## [0.23.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.22.2...maf-sandbox-bicep-v0.23.0) (2026-10-14)


### Features

* **bicep:** refresh the packaged diagnostic catalog ([#1884](https://github.com/sokolaidev/maf-extensions/issues/1884)) ([58cf703](https://github.com/sokolaidev/maf-extensions/commit/58cf70340763df716405cb618e6e3956d662689f))
* support MAF 1.21 across sandbox and compaction packages ([#1900](https://github.com/sokolaidev/maf-extensions/issues/1900)) ([ff70c0d](https://github.com/sokolaidev/maf-extensions/commit/ff70c0da983032c8aa6efcdeaa4f586183ffddec))

## [0.22.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.22.1...maf-sandbox-bicep-v0.22.2) (2026-10-06)


### Fixes

* require MAF 1.20 for session-bound tool approvals ([#1718](https://github.com/sokolaidev/maf-extensions/issues/1718)) ([c18ecbc](https://github.com/sokolaidev/maf-extensions/commit/c18ecbcc94fc3236729ffef74b4590707daa26a8))
* require maf-sandbox 0.48.0 in the dependents, and admit the 0.48 line ([#1747](https://github.com/sokolaidev/maf-extensions/issues/1747)) ([0926d2f](https://github.com/sokolaidev/maf-extensions/commit/0926d2f4a6944e2755a82ce187ef219ee227192b))

## [0.22.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.22.0...maf-sandbox-bicep-v0.22.1) (2026-10-04)


### Fixes

* require maf-sandbox 0.47.0 in the dependents, and admit the 0.47 line ([#1694](https://github.com/sokolaidev/maf-extensions/issues/1694)) ([232537f](https://github.com/sokolaidev/maf-extensions/commit/232537f579281e88ce50d0ff9a3915e8df085907))

## [0.22.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.21.4...maf-sandbox-bicep-v0.22.0) (2026-10-01)


### ⚠ BREAKING CHANGES

* reject empty egress allowlists and let hosts trust network sources ([#1594](https://github.com/sokolaidev/maf-extensions/issues/1594))

### Features

* reject empty egress allowlists and let hosts trust network sources ([#1594](https://github.com/sokolaidev/maf-extensions/issues/1594)) ([719ce60](https://github.com/sokolaidev/maf-extensions/commit/719ce60b91478496ed0afe2f8b8fb23482dd8d45))

## [0.21.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.21.3...maf-sandbox-bicep-v0.21.4) (2026-10-01)


### Fixes

* expose read-time file integrity checks for Bicep and CodeAct ([#1596](https://github.com/sokolaidev/maf-extensions/issues/1596)) ([da775c6](https://github.com/sokolaidev/maf-extensions/commit/da775c6ac4aa82ff27e3edb71dcd2dc384e329d4))

## [0.21.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.21.2...maf-sandbox-bicep-v0.21.3) (2026-09-28)


### Fixes

* require maf-sandbox 0.45.0 in the dependents, and admit the 0.45 line ([#1546](https://github.com/sokolaidev/maf-extensions/issues/1546)) ([2c01a73](https://github.com/sokolaidev/maf-extensions/commit/2c01a738790c4ea2ba452c250715226916c20d20))

## [0.21.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.21.1...maf-sandbox-bicep-v0.21.2) (2026-09-26)


### Fixes

* **bicep:** pass a file whose name starts with a hyphen to the compiler as a path ([#1463](https://github.com/sokolaidev/maf-extensions/issues/1463)) ([db4b29a](https://github.com/sokolaidev/maf-extensions/commit/db4b29a346e0b91300bdece9e03b45552701ea95))
* require maf-sandbox 0.44.0 in the dependents, and admit the 0.44 line ([#1489](https://github.com/sokolaidev/maf-extensions/issues/1489)) ([90e5f6f](https://github.com/sokolaidev/maf-extensions/commit/90e5f6f04f87b18799536401eaab8b2e676be2af))

## [0.21.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.21.0...maf-sandbox-bicep-v0.21.1) (2026-09-24)


### Fixes

* require maf-sandbox 0.43.0 in the dependents, and admit the 0.43 line ([#1431](https://github.com/sokolaidev/maf-extensions/issues/1431)) ([3fb4272](https://github.com/sokolaidev/maf-extensions/commit/3fb4272bc047b35de34fd05e523d15ee7fb70be3))

## [0.21.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.20.0...maf-sandbox-bicep-v0.21.0) (2026-09-22)


### Features

* **bicep:** accept a host Bicep config for validation ([#1405](https://github.com/sokolaidev/maf-extensions/issues/1405)) ([6bb7127](https://github.com/sokolaidev/maf-extensions/commit/6bb712767f599d861c15349d8c379297ef089439))

## [0.20.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.19.0...maf-sandbox-bicep-v0.20.0) (2026-09-22)


### Features

* **bicep:** expose trusted diagnostics from packaged rule catalogs ([#1389](https://github.com/sokolaidev/maf-extensions/issues/1389)) ([2393c3a](https://github.com/sokolaidev/maf-extensions/commit/2393c3ab9801814a5ec4293fbde3e51334368f1e))

## [0.19.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.18.0...maf-sandbox-bicep-v0.19.0) (2026-09-21)


### ⚠ BREAKING CHANGES

* expose structured Bicep verdicts and sanitize core sandbox refusals ([#1363](https://github.com/sokolaidev/maf-extensions/issues/1363))

### Features

* expose structured Bicep verdicts and sanitize core sandbox refusals ([#1363](https://github.com/sokolaidev/maf-extensions/issues/1363)) ([c4816da](https://github.com/sokolaidev/maf-extensions/commit/c4816dacf6bd20908e8ccab300dc5a7cfe93d6d5))


### Fixes

* require the tested agent-framework-core 1.19 floor ([#1346](https://github.com/sokolaidev/maf-extensions/issues/1346)) ([cbbbec5](https://github.com/sokolaidev/maf-extensions/commit/cbbbec501d436cbb6098d6f184a2f60b6c444435))


### Documentation

* clarify package setup, usage and limits ([#1370](https://github.com/sokolaidev/maf-extensions/issues/1370)) ([b0dd379](https://github.com/sokolaidev/maf-extensions/commit/b0dd3791cb18fab0b7c565e327ee872b4620c6f7))

## [0.18.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.17.0...maf-sandbox-bicep-v0.18.0) (2026-09-19)


### ⚠ BREAKING CHANGES

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316))

### Features

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316)) ([a1a2dec](https://github.com/sokolaidev/maf-extensions/commit/a1a2dec8ff5bb936d4c044b666b74dd5dc4c9b1b))


### Fixes

* cap the agent-framework-core pairing below 1.19 in the dependents ([#1299](https://github.com/sokolaidev/maf-extensions/issues/1299)) ([4fb3393](https://github.com/sokolaidev/maf-extensions/commit/4fb3393ea4427285a7b6d5699849ec4786ea851e))

## [0.17.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.16.1...maf-sandbox-bicep-v0.17.0) (2026-09-14)


### ⚠ BREAKING CHANGES

* **sandbox:** rename sandbox agent key to agent_id ([#1205](https://github.com/sokolaidev/maf-extensions/issues/1205))
* require agent-framework-core 1.18 across sandbox tools ([#1181](https://github.com/sokolaidev/maf-extensions/issues/1181))

### Fixes

* **bicep:** sanitize paths in diagnostic messages ([#1232](https://github.com/sokolaidev/maf-extensions/issues/1232)) ([d61b324](https://github.com/sokolaidev/maf-extensions/commit/d61b324e4f9367b50c6c8a0e46fa468096028597))
* remove issue references from package summaries ([#1258](https://github.com/sokolaidev/maf-extensions/issues/1258)) ([c99ec84](https://github.com/sokolaidev/maf-extensions/commit/c99ec84cfb456cb4656611643bc8ad02e22ed807))
* require agent-framework-core 1.18 across sandbox tools ([#1181](https://github.com/sokolaidev/maf-extensions/issues/1181)) ([a9feab2](https://github.com/sokolaidev/maf-extensions/commit/a9feab2d0cab0790c25ace3e2c856fca5ce8c93c))
* **sandbox:** rename sandbox agent key to agent_id ([#1205](https://github.com/sokolaidev/maf-extensions/issues/1205)) ([975c134](https://github.com/sokolaidev/maf-extensions/commit/975c1349d02c4f3bab055892bbb90908734a82db))


### Documentation

* remove issue references from package descriptions ([#1257](https://github.com/sokolaidev/maf-extensions/issues/1257)) ([1f2d5a5](https://github.com/sokolaidev/maf-extensions/commit/1f2d5a59b2d3c41e2f07c492905b88ec9f493d33))
* **sandbox:** clarify trusted sandbox identity configuration ([#1243](https://github.com/sokolaidev/maf-extensions/issues/1243)) ([619f11e](https://github.com/sokolaidev/maf-extensions/commit/619f11e206c4e1f495bd8948776bf726aa6225b7))

## [0.16.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.16.0...maf-sandbox-bicep-v0.16.1) (2026-09-12)


### Fixes

* require maf-sandbox 0.39.0 in the dependents, and admit the 0.39 line ([#1179](https://github.com/sokolaidev/maf-extensions/issues/1179)) ([8475d6b](https://github.com/sokolaidev/maf-extensions/commit/8475d6bb3fbd4166f8e062eecb9fa35bb9fb5910))

## [0.16.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.15.1...maf-sandbox-bicep-v0.16.0) (2026-09-11)


### ⚠ BREAKING CHANGES

* **sandbox:** preserve exec bytes and expose safe text views ([#1100](https://github.com/sokolaidev/maf-extensions/issues/1100))
* **sandbox:** resolve workload paths against backend storage bases ([#1090](https://github.com/sokolaidev/maf-extensions/issues/1090))

### Features

* **sandbox:** preserve exec bytes and expose safe text views ([#1100](https://github.com/sokolaidev/maf-extensions/issues/1100)) ([69daefa](https://github.com/sokolaidev/maf-extensions/commit/69daefaff889f3a31049cdf9dcf6c707fa5ef39a))
* **sandbox:** resolve workload paths against backend storage bases ([#1090](https://github.com/sokolaidev/maf-extensions/issues/1090)) ([1d93a39](https://github.com/sokolaidev/maf-extensions/commit/1d93a39e2dc30a7f6ddc5dba17a4a4fc201ff9e9))

## [0.15.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.15.0...maf-sandbox-bicep-v0.15.1) (2026-09-10)


### Fixes

* **bicep:** skip module restore when egress is closed ([#1085](https://github.com/sokolaidev/maf-extensions/issues/1085)) ([992b40b](https://github.com/sokolaidev/maf-extensions/commit/992b40bb2659fda9a07ba9a181f947aaba1824c4))

## [0.15.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.14.2...maf-sandbox-bicep-v0.15.0) (2026-09-10)


### ⚠ BREAKING CHANGES

* let core label guidance and weaken results from file reads ([#1054](https://github.com/sokolaidev/maf-extensions/issues/1054))

### Features

* **bicep:** keep confined validation sandboxes warm between calls ([#1068](https://github.com/sokolaidev/maf-extensions/issues/1068)) ([f14fb1c](https://github.com/sokolaidev/maf-extensions/commit/f14fb1c93ec75d942d56b50945a26393523ae6c6))
* let core label guidance and weaken results from file reads ([#1054](https://github.com/sokolaidev/maf-extensions/issues/1054)) ([afcd44d](https://github.com/sokolaidev/maf-extensions/commit/afcd44d061f94c5d9060de14a6321a7299cc67a3))


### Fixes

* **bicep:** keep caches and temporary profiles inside each call directory ([#1042](https://github.com/sokolaidev/maf-extensions/issues/1042)) ([658ec43](https://github.com/sokolaidev/maf-extensions/commit/658ec43448e6cb11f4422ea7eabc1324dffa6869))

## [0.14.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.14.1...maf-sandbox-bicep-v0.14.2) (2026-09-08)


### Fixes

* require maf-sandbox 0.36.0 in the dependents, and admit the 0.36 line ([#1018](https://github.com/sokolaidev/maf-extensions/issues/1018)) ([d58e1ac](https://github.com/sokolaidev/maf-extensions/commit/d58e1ac02d0372e356cf00dbce5fe59c38b35324))

## [0.14.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.14.0...maf-sandbox-bicep-v0.14.1) (2026-09-07)


### Fixes

* require maf-sandbox 0.35.0 in the packages that use it ([#991](https://github.com/sokolaidev/maf-extensions/issues/991)) ([a0a063e](https://github.com/sokolaidev/maf-extensions/commit/a0a063e2a459d3dbe1599703d5d410410488d032))

## [0.14.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.13.1...maf-sandbox-bicep-v0.14.0) (2026-09-06)


### ⚠ BREAKING CHANGES

* **bicep:** the standing sentence is its own trusted item, so a hidden result no longer reads as a clean one ([#925](https://github.com/sokolaidev/maf-extensions/issues/925))

### Features

* **bicep:** the standing sentence is its own trusted item, so a hidden result no longer reads as a clean one ([#925](https://github.com/sokolaidev/maf-extensions/issues/925)) ([5759272](https://github.com/sokolaidev/maf-extensions/commit/5759272b2f64292542d2fecc9a48b2141af0e8f2))

## [0.13.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.13.0...maf-sandbox-bicep-v0.13.1) (2026-09-06)


### Fixes

* admit maf-sandbox 0.35 in the dependents' range, and require 0.34 in the samples ([#930](https://github.com/sokolaidev/maf-extensions/issues/930)) ([4293f12](https://github.com/sokolaidev/maf-extensions/commit/4293f1224533f5074eb204321af6824b03268691))

## [0.13.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.12.0...maf-sandbox-bicep-v0.13.0) (2026-09-05)


### ⚠ BREAKING CHANGES

* require maf-sandbox 0.33.0 in the dependents and 0.33 in the samples, and do not admit 0.34 ([#909](https://github.com/sokolaidev/maf-extensions/issues/909))
* both kinds declare untrusted rather than leaving it to a tier neither controls ([#887](https://github.com/sokolaidev/maf-extensions/issues/887))

### Features

* require maf-sandbox 0.33.0 in the dependents and 0.33 in the samples, and do not admit 0.34 ([#909](https://github.com/sokolaidev/maf-extensions/issues/909)) ([51fb831](https://github.com/sokolaidev/maf-extensions/commit/51fb831f7560f08571c8279e6259badc3cfe0675))


### Fixes

* both kinds declare untrusted rather than leaving it to a tier neither controls ([#887](https://github.com/sokolaidev/maf-extensions/issues/887)) ([3167e8f](https://github.com/sokolaidev/maf-extensions/commit/3167e8f40f2134fc70825f11fa1b9fb4dc89c989))

## [0.12.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.11.0...maf-sandbox-bicep-v0.12.0) (2026-09-04)


### ⚠ BREAKING CHANGES

* CallerContext.list_files now answers with ListedFile entries. A kind reading store.read directly is unaffected and stays unlabelled; SandboxToolSession.read_file is the surface that carries the label.

### Features

* a kind is handed the labels of the files it was named, and reads them as labelled items ([#876](https://github.com/sokolaidev/maf-extensions/issues/876)) ([796e03b](https://github.com/sokolaidev/maf-extensions/commit/796e03bcd4ffc07fa3fd55e7a3e953d204a35e4a))

## [0.11.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.10.1...maf-sandbox-bicep-v0.11.0) (2026-09-02)


### ⚠ BREAKING CHANGES

* **bicep:** bicep_validate no longer declares source_integrity="trusted"
* require maf-sandbox 0.30.0 in the dependents and 0.29 in the samples, and admit 0.31 ([#789](https://github.com/sokolaidev/maf-extensions/issues/789))

### Features

* a kind can know which tool call arguments the framework rewrote ([#827](https://github.com/sokolaidev/maf-extensions/issues/827)) ([c83160e](https://github.com/sokolaidev/maf-extensions/commit/c83160ec727f2a94e7facf46e3584a7984407fa6))
* a refusal names a rejected file by its position rather than echoing a value that is not a name ([#818](https://github.com/sokolaidev/maf-extensions/issues/818)) ([5123e52](https://github.com/sokolaidev/maf-extensions/commit/5123e52321766a70d079e26d369116cdf912fbfe))
* require maf-sandbox 0.30.0 in the dependents and 0.29 in the samples, and admit 0.31 ([#789](https://github.com/sokolaidev/maf-extensions/issues/789)) ([670a005](https://github.com/sokolaidev/maf-extensions/commit/670a0055f180c83aae50179055dd84b01bbca0f5))


### Fixes

* **bicep:** the diagnostics quote model-authored Bicep, so the tool declares no source_integrity ([#814](https://github.com/sokolaidev/maf-extensions/issues/814)) ([0880d65](https://github.com/sokolaidev/maf-extensions/commit/0880d65b352f1363a8180f85befdde936c515bf8))

## [0.10.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.10.0...maf-sandbox-bicep-v0.10.1) (2026-09-01)


### Fixes

* every dependent admits maf-sandbox 0.29, and the samples floor on 0.28 ([#779](https://github.com/sokolaidev/maf-extensions/issues/779)) ([71c917a](https://github.com/sokolaidev/maf-extensions/commit/71c917a8d7ae9e253a30cb38e2fb25c393332fc1))

## [0.10.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.8...maf-sandbox-bicep-v0.10.0) (2026-08-29)


### ⚠ BREAKING CHANGES

* a scope purge reports what it could not delete ([#681](https://github.com/sokolaidev/maf-extensions/issues/681))

### Features

* a scope purge reports what it could not delete ([#681](https://github.com/sokolaidev/maf-extensions/issues/681)) ([739481d](https://github.com/sokolaidev/maf-extensions/commit/739481df3b7903c7f0015fee81282027666bc1ba))


### Fixes

* admit maf-sandbox 0.27 in the dependents' range, and require 0.26 in the samples ([#748](https://github.com/sokolaidev/maf-extensions/issues/748)) ([f905461](https://github.com/sokolaidev/maf-extensions/commit/f9054614f061ffacf53abbbc174501f2d5be5a74))
* require maf-sandbox 0.27.0 in the dependents and 0.27 in the samples, and admit 0.28 ([#751](https://github.com/sokolaidev/maf-extensions/issues/751)) ([49d2a75](https://github.com/sokolaidev/maf-extensions/commit/49d2a758f60f3ffd503e5a94ea2b082c4d36ce9e))

## [0.9.8](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.7...maf-sandbox-bicep-v0.9.8) (2026-08-26)


### Fixes

* require maf-sandbox 0.25.0 in the dependents and 0.25 in the samples, and admit 0.26 ([#690](https://github.com/sokolaidev/maf-extensions/issues/690)) ([07f4a03](https://github.com/sokolaidev/maf-extensions/commit/07f4a0316acc74b0dc9a71f15dc4b9be943922bd))

## [0.9.7](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.6...maf-sandbox-bicep-v0.9.7) (2026-08-25)


### Fixes

* require maf-sandbox 0.24.0 in the dependents and 0.24 in the samples, and admit 0.25 ([#665](https://github.com/sokolaidev/maf-extensions/issues/665)) ([b410d73](https://github.com/sokolaidev/maf-extensions/commit/b410d73ac866f2abd19cf3e550f60f26920d5344))

## [0.9.6](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.5...maf-sandbox-bicep-v0.9.6) (2026-08-24)


### Documentation

* wslc 0.11.1 and bicep 0.9.5 never reached PyPI either, and where their code ships ([#654](https://github.com/sokolaidev/maf-extensions/issues/654)) ([e198594](https://github.com/sokolaidev/maf-extensions/commit/e19859405ed78bdc2c356d5d8f2ceb727e44441c))

## [0.9.5](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.4...maf-sandbox-bicep-v0.9.5) (2026-08-24)

> **Correction, added after the release.** This version was tagged and a GitHub Release was created for it, but **it never reached PyPI** — so there is no `maf-sandbox-bicep` 0.9.5 to install. The publish run failed before the upload, on a check that refused a state no publishing order can reach around: every published sibling still capped below the core this version requires, and the first package to move can only ever be alone there ([#653](https://github.com/sokolaidev/maf-extensions/pull/653)). The tag records the right commit and no artifact was ever built from it.
>
> The run cannot simply be repeated. Release tags here cannot be moved, anything under `scripts/` binds at the ref being published — so the tag carries the check that refused it, not the fix — and the `pypi` environment admits tag refs only, so a dispatch from a branch that does carry the fix cannot mint a publishing credential. This version number is spent rather than reused. **The code these entries describe ships in 0.9.6**, whose own section says so and is otherwise the same tree.
>
> The entries below are left in place: they are accurate about the commit, and deleting them would hide why this version exists at all.


### Fixes

* require maf-sandbox 0.23.1 in the dependents and 0.23 in the samples, and admit 0.24 ([#652](https://github.com/sokolaidev/maf-extensions/issues/652)) ([f03d7f0](https://github.com/sokolaidev/maf-extensions/commit/f03d7f06d48a44079bc53d57337b06c5440870ae))


### Documentation

* the four versions tagged on 24 August never reached PyPI ([#646](https://github.com/sokolaidev/maf-extensions/issues/646)) ([2d35b50](https://github.com/sokolaidev/maf-extensions/commit/2d35b504c9b3e6f84943ef8fba4a9dd92a2c303c))

## [0.9.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.3...maf-sandbox-bicep-v0.9.4) (2026-08-24)

> **Correction, added after the release.** This version was tagged and a GitHub Release was created for it, but **it never reached PyPI** — so there is no `maf-sandbox-bicep` 0.9.4 to install. The publish run failed before the upload, on a repository test that read the tags of a shallow checkout ([#645](https://github.com/sokolaidev/maf-extensions/pull/645)); the tag records the right commit and no artifact was ever built from it.
>
> Release tags here cannot be moved, so this version number is spent rather than reused. **The code these entries describe ships in 0.9.6**, whose own section says so and is otherwise the same tree.
>
> The entries below are left in place: they are accurate about the commit, and deleting them would hide why this version exists at all.


### Fixes

* require maf-sandbox 0.22.0 in the dependents and 0.22 in the samples, and admit 0.23 ([#619](https://github.com/sokolaidev/maf-extensions/issues/619)) ([d8e122a](https://github.com/sokolaidev/maf-extensions/commit/d8e122a8f67e710704a4ffa0c11fdbebdaefb84e))

## [0.9.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.2...maf-sandbox-bicep-v0.9.3) (2026-08-23)


### Fixes

* require maf-sandbox 0.21.0 in the dependents and 0.21 in the samples, and admit 0.22 ([#596](https://github.com/sokolaidev/maf-extensions/issues/596)) ([1028a57](https://github.com/sokolaidev/maf-extensions/commit/1028a57e16d2fe5cb3aa0b3b948680e52fce90c3))

## [0.9.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.1...maf-sandbox-bicep-v0.9.2) (2026-08-22)


### Fixes

* require maf-sandbox 0.20.0 in the dependents and 0.20 in the samples, and admit 0.21 ([#564](https://github.com/sokolaidev/maf-extensions/issues/564)) ([727af26](https://github.com/sokolaidev/maf-extensions/commit/727af26c6db27a0de11a901d531f7183fda8426d))

## [0.9.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.9.0...maf-sandbox-bicep-v0.9.1) (2026-08-22)


### Documentation

* say what the 0.19 egress change breaks, and what to do about it ([#543](https://github.com/sokolaidev/maf-extensions/issues/543)) ([4b736de](https://github.com/sokolaidev/maf-extensions/commit/4b736de3368feb7fca0ffe36f2b607214d376d44))

## [0.9.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.8.1...maf-sandbox-bicep-v0.9.0) (2026-08-21)


### ⚠ BREAKING CHANGES

* backends declare egress_modes and kinds run a chosen egress mode ([#530](https://github.com/sokolaidev/maf-extensions/issues/530))

### Features

* backends declare egress_modes and kinds run a chosen egress mode ([#530](https://github.com/sokolaidev/maf-extensions/issues/530)) ([cc9a85f](https://github.com/sokolaidev/maf-extensions/commit/cc9a85f3155235e7a73fb5a14fcc79b696d37bd5))


### Fixes

* require maf-sandbox 0.19.0 in the dependents and 0.19 in the samples, and admit 0.20 ([#540](https://github.com/sokolaidev/maf-extensions/issues/540)) ([ae825c2](https://github.com/sokolaidev/maf-extensions/commit/ae825c2c8fd5e105402470c788b24371a77efa7c))

## [0.8.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.8.0...maf-sandbox-bicep-v0.8.1) (2026-08-21)


### Fixes

* **kinds:** wire kinds to framework-owned call directories ([#500](https://github.com/sokolaidev/maf-extensions/issues/500)) ([91fd4d1](https://github.com/sokolaidev/maf-extensions/commit/91fd4d18b3ef9dff5223713d26e78614eb847fb7))

## [0.8.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.7.5...maf-sandbox-bicep-v0.8.0) (2026-08-20)


### ⚠ BREAKING CHANGES

* Sandbox.write_file now requires the keyword-only working_directory argument and refuses paths that escape it, pass through symlinked parents, target symlinks, or name the working directory itself.

### Features

* require a working directory for write_file and refuse paths that escape it ([#488](https://github.com/sokolaidev/maf-extensions/issues/488)) ([49795fa](https://github.com/sokolaidev/maf-extensions/commit/49795fa78a968451eef55fe27cd8784106f4ccc3))


### Fixes

* require maf-sandbox 0.18.0 in the dependents and 0.18 in the samples, and admit 0.19 ([#494](https://github.com/sokolaidev/maf-extensions/issues/494)) ([dd12d77](https://github.com/sokolaidev/maf-extensions/commit/dd12d7745b526052268b2124803e549b1e8c3d7f))

## [0.7.5](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.7.4...maf-sandbox-bicep-v0.7.5) (2026-08-19)


### Fixes

* require maf-sandbox 0.17.0 in the dependents and 0.17 in the samples, and admit 0.18 ([#472](https://github.com/sokolaidev/maf-extensions/issues/472)) ([dffd936](https://github.com/sokolaidev/maf-extensions/commit/dffd936ed3cb3c6a49d1dce0776ba321ee4d1dda))

## [0.7.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.7.3...maf-sandbox-bicep-v0.7.4) (2026-08-17)


### Bug Fixes

* require maf-sandbox 0.16.0 in the dependents and 0.16 in the samples, and admit 0.17 ([#386](https://github.com/sokolaidev/maf-extensions/issues/386)) ([7133401](https://github.com/sokolaidev/maf-extensions/commit/713340192dbc710c9c18f498a6615fc401332682))

## [0.7.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.7.2...maf-sandbox-bicep-v0.7.3) (2026-08-16)


### Bug Fixes

* admit maf-sandbox 0.16 in the dependents' range ([#358](https://github.com/sokolaidev/maf-extensions/issues/358)) ([0851c47](https://github.com/sokolaidev/maf-extensions/commit/0851c472294210956a53a670a5f324434d32bcd1))

## [0.7.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.7.1...maf-sandbox-bicep-v0.7.2) (2026-08-14)


### Bug Fixes

* admit maf-sandbox 0.15 in the dependents' range ([#335](https://github.com/sokolaidev/maf-extensions/issues/335)) ([fc2ad7c](https://github.com/sokolaidev/maf-extensions/commit/fc2ad7c4f24edaa1a4b1c4501056195525de41b5))

## [0.7.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.7.0...maf-sandbox-bicep-v0.7.1) (2026-08-14)


### Bug Fixes

* admit maf-sandbox 0.14 in the dependents' range ([#316](https://github.com/sokolaidev/maf-extensions/issues/316)) ([c3777f0](https://github.com/sokolaidev/maf-extensions/commit/c3777f079ada6d6ee11502170e383513d54c6972))

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.6.0...maf-sandbox-bicep-v0.7.0) (2026-08-14)


### Features

* consolidate every work_dir onto /maf-sandbox/work ([#267](https://github.com/sokolaidev/maf-extensions/issues/267)) ([0f5c6c2](https://github.com/sokolaidev/maf-extensions/commit/0f5c6c2a91e611fbf58927618f848887cb2bc683))


### Bug Fixes

* require maf-sandbox 0.12.0 and admit 0.13 in the dependents' range ([#252](https://github.com/sokolaidev/maf-extensions/issues/252)) ([fb92562](https://github.com/sokolaidev/maf-extensions/commit/fb925620a4d6ad844512f34444bfafe04e81e827))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.6...maf-sandbox-bicep-v0.6.0) (2026-08-12)


### ⚠ BREAKING CHANGES

* "workspace" is gone from the public vocabulary; rename at the call site. `WorkspaceContext` is now `CallerContext`, and `make_workspace_context` is `make_caller_context` — whose first parameter is `list_files` rather than `store_walker`. `bicep_validate_tool` and `execute_code_tool` take `file_store=` where they took `workspace_store=`. `maf_sandbox_bicep.safe_workspace_path` is `safe_listed_path`. `work_dir` and `working_directory` are unchanged: they name the guest's working directory and were never this concept.

### Features

* retire "workspace" from the vocabulary — CallerContext, file_store, list_files ([#240](https://github.com/sokolaidev/maf-extensions/issues/240)) ([e746982](https://github.com/sokolaidev/maf-extensions/commit/e746982d42707e6c4599ba1ec927797b25d360e8))


### Bug Fixes

* require maf-sandbox 0.11.0 and admit 0.12 in the dependents' range ([#244](https://github.com/sokolaidev/maf-extensions/issues/244)) ([0968308](https://github.com/sokolaidev/maf-extensions/commit/096830831e4a5b0742206cdff8869ab0f3e4694c))

## [0.5.6](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.5...maf-sandbox-bicep-v0.5.6) (2026-08-12)


### Bug Fixes

* require maf-sandbox 0.10.0 and admit 0.11 in the dependents' range ([#231](https://github.com/sokolaidev/maf-extensions/issues/231)) ([353c1b3](https://github.com/sokolaidev/maf-extensions/commit/353c1b34f8c2d1d8f5f32dfa260913c27d50ab60))

## [0.5.5](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.4...maf-sandbox-bicep-v0.5.5) (2026-08-12)


### Bug Fixes

* admit maf-sandbox 0.10 in the dependents' range ([#219](https://github.com/sokolaidev/maf-extensions/issues/219)) ([f0b3f94](https://github.com/sokolaidev/maf-extensions/commit/f0b3f942f132cefeb35e4b2d90b98765d2905ffc))

## [0.5.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.3...maf-sandbox-bicep-v0.5.4) (2026-08-11)


### Bug Fixes

* require maf-sandbox 0.8.0 and admit 0.9 in the dependents' range ([#194](https://github.com/sokolaidev/maf-extensions/issues/194)) ([cedc67c](https://github.com/sokolaidev/maf-extensions/commit/cedc67c504ec7785543222120ed08a56ad28062d))

## [0.5.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.2...maf-sandbox-bicep-v0.5.3) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.8 in the dependents' range ([#179](https://github.com/sokolaidev/maf-extensions/issues/179)) ([8918fe8](https://github.com/sokolaidev/maf-extensions/commit/8918fe8dec6e7f076d448ae521c8a07634f5aa02))

## [0.5.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.1...maf-sandbox-bicep-v0.5.2) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.7 in the dependents' range ([#157](https://github.com/sokolaidev/maf-extensions/issues/157)) ([cb4d296](https://github.com/sokolaidev/maf-extensions/commit/cb4d296aa9b5af26a207f16632b63ec6640bbace))
* require maf-sandbox 0.7.0 in the packages that use it ([#170](https://github.com/sokolaidev/maf-extensions/issues/170)) ([4236d7c](https://github.com/sokolaidev/maf-extensions/commit/4236d7c9ab7086f7f0a4fa59771eb9d61f6eb04e))

## [0.5.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.5.0...maf-sandbox-bicep-v0.5.1) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.6.0 in the dependents' range ([#150](https://github.com/sokolaidev/maf-extensions/issues/150)) ([f2e2ca1](https://github.com/sokolaidev/maf-extensions/commit/f2e2ca13d447f5885dc6d2b2d0b8d2f3e5bbb206))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.4.0...maf-sandbox-bicep-v0.5.0) (2026-08-10)

> **Correction, added after the release.** This version contains **no functional change to `maf-sandbox-bicep`**. Its entire diff against 0.4.0 is a one-word comment: a parameter named in a code comment was renamed to match its new spelling. There is no breaking change and no feature here, and upgrading from 0.4.0 requires nothing.
>
> The entries below are accurate about the commit and misleading about this package. [#113](https://github.com/sokolaidev/maf-extensions/pull/113) implemented the `FILES_OUT` surface in **`maf-sandbox`**, and that is where its breaking change and its feature live — released as `maf-sandbox` 0.6.0. The comment fix rode along in the same commit, and release-please attributes a commit to every package whose files it touches, so this package inherited the commit's type and its changelog text.
>
> Left in place rather than deleted: the generated entries are the honest record of what release-please saw, and removing them would hide why this version exists at all.

### ⚠ BREAKING CHANGES

* implement the FILES_OUT protocol surface and artifact landing ([#113](https://github.com/sokolaidev/maf-extensions/issues/113))

### Features

* implement the FILES_OUT protocol surface and artifact landing ([#113](https://github.com/sokolaidev/maf-extensions/issues/113)) ([92e7a0f](https://github.com/sokolaidev/maf-extensions/commit/92e7a0f22cc4c3f757218d5ec2ae58a41d912f1f))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.3.1...maf-sandbox-bicep-v0.4.0) (2026-08-10)


### ⚠ BREAKING CHANGES

* replace deployed with a minimum-isolation floor, and match declared capabilities ([#96](https://github.com/sokolaidev/maf-extensions/issues/96))

### Features

* replace deployed with a minimum-isolation floor, and match declared capabilities ([#96](https://github.com/sokolaidev/maf-extensions/issues/96)) ([b5990ee](https://github.com/sokolaidev/maf-extensions/commit/b5990ee492bca09a0e267172216c087be1db647a))


### Bug Fixes

* admit maf-sandbox 0.4.0 in the dependents' range ([#92](https://github.com/sokolaidev/maf-extensions/issues/92)) ([101dccb](https://github.com/sokolaidev/maf-extensions/commit/101dccbcf4178d7155d646361d1ea3422cac6f7f))
* require maf-sandbox 0.5.0 in the packages that use it ([#102](https://github.com/sokolaidev/maf-extensions/issues/102)) ([cd19b00](https://github.com/sokolaidev/maf-extensions/commit/cd19b0051254e32683dfa07580506e44fb71f41a))

## [0.3.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.3.0...maf-sandbox-bicep-v0.3.1) (2026-08-09)


### Bug Fixes

* admit maf-sandbox 0.3.0 in the dependents' range ([#78](https://github.com/sokolaidev/maf-extensions/issues/78)) ([89ccab0](https://github.com/sokolaidev/maf-extensions/commit/89ccab01cb4485f8d13ed1b75ae46b074f2afff2))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.2.2...maf-sandbox-bicep-v0.3.0) (2026-08-09)


### ⚠ BREAKING CHANGES

* rename maf-sandbox-aca to maf-sandbox-acas ([#73](https://github.com/sokolaidev/maf-extensions/issues/73))

### Features

* rename maf-sandbox-aca to maf-sandbox-acas ([#73](https://github.com/sokolaidev/maf-extensions/issues/73)) ([c1f3395](https://github.com/sokolaidev/maf-extensions/commit/c1f3395e6be0c050e65365bdfdf1a65a22bac442))

## [0.2.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.2.1...maf-sandbox-bicep-v0.2.2) (2026-08-09)


### Bug Fixes

* **aca:** stop two concurrent calls for one key from creating two sandboxes ([#58](https://github.com/sokolaidev/maf-extensions/issues/58)) ([b3641ea](https://github.com/sokolaidev/maf-extensions/commit/b3641ea299e9805039cdbad3b3ab4745a6d40f39))

## [0.2.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.2.0...maf-sandbox-bicep-v0.2.1) (2026-08-08)


### Documentation

* stop naming the current version in the experimental notices ([#52](https://github.com/sokolaidev/maf-extensions/issues/52)) ([a358066](https://github.com/sokolaidev/maf-extensions/commit/a35806659b5da63b144e111e2d5e8023f0e00adc))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.1.2...maf-sandbox-bicep-v0.2.0) (2026-08-08)


### ⚠ BREAKING CHANGES

* backends declare what egress they can enforce, and a workload refuses one that cannot ([#40](https://github.com/sokolaidev/maf-extensions/issues/40))

### Features

* backends declare what egress they can enforce, and a workload refuses one that cannot ([#40](https://github.com/sokolaidev/maf-extensions/issues/40)) ([4310250](https://github.com/sokolaidev/maf-extensions/commit/43102501bae173710fedddbb1ea7ab5a27e2def4))


### Bug Fixes

* admit the maf-sandbox version being released, so the release can build ([#46](https://github.com/sokolaidev/maf-extensions/issues/46)) ([bee6930](https://github.com/sokolaidev/maf-extensions/commit/bee69302aadb1608f9e640c891edc43ce7f94531))
* require the maf-sandbox that has the API these packages use ([#47](https://github.com/sokolaidev/maf-extensions/issues/47)) ([63f6677](https://github.com/sokolaidev/maf-extensions/commit/63f667795b23033748f88d75bd903462c65a383d))

## [0.1.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.1.1...maf-sandbox-bicep-v0.1.2) (2026-08-08)


### Bug Fixes

* tell a listing miss apart from an unsafe name ([#27](https://github.com/sokolaidev/maf-extensions/issues/27)) ([a1f8ead](https://github.com/sokolaidev/maf-extensions/commit/a1f8ead17de82d3952c0bc92f7a55bb2e8c7d0ea))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-bicep-v0.1.0...maf-sandbox-bicep-v0.1.1) (2026-08-08)


### Documentation

* add a samples/ tree, starting with a one-turn Bicep validation agent ([#19](https://github.com/sokolaidev/maf-extensions/issues/19)) ([c2fa24d](https://github.com/sokolaidev/maf-extensions/commit/c2fa24d55b2e35b80ae027d6959067c6ebec1224))

## [0.1.0] - 2026-08-07

Initial extraction. `maf-sandbox-bicep` was split out of `maf-sandbox-aca` as the first sandbox *kind*: `bicep_validate`, a Microsoft Agent Framework tool that writes an agent's authored files into a sandbox, runs `bicep build` and `bicep lint` there, and returns the compiler's SARIF diagnostics as structured text. It imports no Azure SDK and no sandbox lifecycle code — only `maf-sandbox`'s protocol and `agent-framework-core`. This release also adds the publish-ready packaging metadata (license, classifiers, authors, self-contained tool configs) and the import-time experimental notice — no behavioral change to the tool itself.
