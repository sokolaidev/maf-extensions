# Changelog

## [0.30.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.29.0...maf-sandbox-codeact-v0.30.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.29.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.28.1...maf-sandbox-codeact-v0.29.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.28.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.28.0...maf-sandbox-codeact-v0.28.1) (2026-12-05)


### Fixes

* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.28.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.27.0...maf-sandbox-codeact-v0.28.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.27.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.26.2...maf-sandbox-codeact-v0.27.0) (2026-11-20)


### Features

* **sandbox:** expose fixed result sentences on attached tools ([#2683](https://github.com/sokolaidev/maf-extensions/issues/2683)) ([822f8bf](https://github.com/sokolaidev/maf-extensions/commit/822f8bf4efdd3c7fbcb050db8a1b82c57fd4258a))


### Fixes

* preserve sandbox diagnostics with FIDES quarantine disabled ([#2668](https://github.com/sokolaidev/maf-extensions/issues/2668)) ([ed3cede](https://github.com/sokolaidev/maf-extensions/commit/ed3ceded1c2de309ed4d707f396f90906cec20a7))

## [0.26.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.26.1...maf-sandbox-codeact-v0.26.2) (2026-11-04)


### Fixes

* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))
* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.26.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.26.0...maf-sandbox-codeact-v0.26.1) (2026-10-29)


### Miscellaneous

* select 0.26.1 as the maf-sandbox-codeact replacement release ([#2301](https://github.com/sokolaidev/maf-extensions/issues/2301)) ([86318d9](https://github.com/sokolaidev/maf-extensions/commit/86318d9ca2acf2b50f4a510326b3352c34f0b668))

## [0.26.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.25.0...maf-sandbox-codeact-v0.26.0) (2026-10-28)

> **Correction, added after the release.** The PyPI artifacts of this version were published from `main` rather than from the `maf-sandbox-codeact-v0.26.0` tag: the [publish run at the tag](https://github.com/sokolaidev/maf-extensions/actions/runs/40771955906) failed in its test gate, and the [replacement run](https://github.com/sokolaidev/maf-extensions/actions/runs/40798281000) was dispatched with `--ref main`. Their attestations therefore name `refs/heads/main`, which a consumer that requires the release tag's ref rejects. The replacement release is planned as `0.26.1`, published from its own tag, with no code change ([#2298](https://github.com/sokolaidev/maf-extensions/pull/2298) recorded this note without the `Release-As` footer that selects it). The existing release and tag remain unchanged.


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.25.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.24.1...maf-sandbox-codeact-v0.25.0) (2026-10-18)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))

## [0.24.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.24.0...maf-sandbox-codeact-v0.24.1) (2026-10-14)


### Miscellaneous

* document the unpublished maf-sandbox-codeact 0.24.0 release ([#1945](https://github.com/sokolaidev/maf-extensions/issues/1945)) ([3bfb294](https://github.com/sokolaidev/maf-extensions/commit/3bfb29457d6b22123ceb89b8f79c109fd72feff8))

## [0.24.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.23.0...maf-sandbox-codeact-v0.24.0) (2026-10-14)

> **Correction, added after the release.** This version was tagged and a GitHub Release was created, but it never reached PyPI. The [publish run](https://github.com/sokolaidev/maf-extensions/actions/runs/38627963525/job/116071880893) stopped before build and upload because the repository's MXC ownership race test required exactly one successful contender even when SQLite safely refused both under lock contention. [#1943](https://github.com/sokolaidev/maf-extensions/pull/1943) corrects that test; the replacement release is planned as `0.24.1`, carrying the MAF 1.21 support recorded below. The existing release and tag remain unchanged.


### Features

* support MAF 1.21 across sandbox and compaction packages ([#1900](https://github.com/sokolaidev/maf-extensions/issues/1900)) ([ff70c0d](https://github.com/sokolaidev/maf-extensions/commit/ff70c0da983032c8aa6efcdeaa4f586183ffddec))

## [0.23.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.22.1...maf-sandbox-codeact-v0.23.0) (2026-10-11)


### Features

* **codeact:** allow hosts to disable nested host-tool calls ([#1861](https://github.com/sokolaidev/maf-extensions/issues/1861)) ([85447fc](https://github.com/sokolaidev/maf-extensions/commit/85447fc934320160f2dad46222ca6c8ed75ac0f6))

## [0.22.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.22.0...maf-sandbox-codeact-v0.22.1) (2026-10-06)


### Fixes

* require MAF 1.20 for session-bound tool approvals ([#1718](https://github.com/sokolaidev/maf-extensions/issues/1718)) ([c18ecbc](https://github.com/sokolaidev/maf-extensions/commit/c18ecbcc94fc3236729ffef74b4590707daa26a8))
* require maf-sandbox 0.48.0 in the dependents, and admit the 0.48 line ([#1747](https://github.com/sokolaidev/maf-extensions/issues/1747)) ([0926d2f](https://github.com/sokolaidev/maf-extensions/commit/0926d2f4a6944e2755a82ce187ef219ee227192b))

## [0.22.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.21.4...maf-sandbox-codeact-v0.22.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* select backend-owned program channels and confirm host-tool delivery ([#1664](https://github.com/sokolaidev/maf-extensions/issues/1664))

### Features

* locate withheld CodeAct outputs through their sink ([#1683](https://github.com/sokolaidev/maf-extensions/issues/1683)) ([62606e8](https://github.com/sokolaidev/maf-extensions/commit/62606e862be2a551f368163b1281a90554abd2e1))
* select backend-owned program channels and confirm host-tool delivery ([#1664](https://github.com/sokolaidev/maf-extensions/issues/1664)) ([5d09f66](https://github.com/sokolaidev/maf-extensions/commit/5d09f6670aeddc8569ad5ce79d8c2e7f2c17b7d5))

## [0.21.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.21.3...maf-sandbox-codeact-v0.21.4) (2026-10-01)


### Fixes

* require maf-sandbox 0.46.0 in the dependents, and admit the 0.46 line ([#1619](https://github.com/sokolaidev/maf-extensions/issues/1619)) ([868fb2d](https://github.com/sokolaidev/maf-extensions/commit/868fb2d457409ccf099052333d473598db290f84))


### Documentation

* record completed method-scoped egress support ([#1615](https://github.com/sokolaidev/maf-extensions/issues/1615)) ([b2f308b](https://github.com/sokolaidev/maf-extensions/commit/b2f308bc20d423ad3c06d8674bc92f088caefed9))

## [0.21.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.21.2...maf-sandbox-codeact-v0.21.3) (2026-10-01)


### Fixes

* expose read-time file integrity checks for Bicep and CodeAct ([#1596](https://github.com/sokolaidev/maf-extensions/issues/1596)) ([da775c6](https://github.com/sokolaidev/maf-extensions/commit/da775c6ac4aa82ff27e3edb71dcd2dc384e329d4))

## [0.21.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.21.1...maf-sandbox-codeact-v0.21.2) (2026-09-28)


### Fixes

* require maf-sandbox 0.45.0 in the dependents, and admit the 0.45 line ([#1546](https://github.com/sokolaidev/maf-extensions/issues/1546)) ([2c01a73](https://github.com/sokolaidev/maf-extensions/commit/2c01a738790c4ea2ba452c250715226916c20d20))

## [0.21.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.21.0...maf-sandbox-codeact-v0.21.1) (2026-09-26)


### Fixes

* require maf-sandbox 0.44.0 in the dependents, and admit the 0.44 line ([#1489](https://github.com/sokolaidev/maf-extensions/issues/1489)) ([90e5f6f](https://github.com/sokolaidev/maf-extensions/commit/90e5f6f04f87b18799536401eaab8b2e676be2af))

## [0.21.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.20.0...maf-sandbox-codeact-v0.21.0) (2026-09-24)


### Features

* keep guest HTTP credentials in isolated per-call gateways ([#1427](https://github.com/sokolaidev/maf-extensions/issues/1427)) ([e51eb13](https://github.com/sokolaidev/maf-extensions/commit/e51eb13fa43ad6aa737aa64ffc599efc5ce441ec))


### Fixes

* require maf-sandbox 0.43.0 in the dependents, and admit the 0.43 line ([#1431](https://github.com/sokolaidev/maf-extensions/issues/1431)) ([3fb4272](https://github.com/sokolaidev/maf-extensions/commit/3fb4272bc047b35de34fd05e523d15ee7fb70be3))

## [0.20.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.19.0...maf-sandbox-codeact-v0.20.0) (2026-09-21)


### ⚠ BREAKING CHANGES

* **codeact:** answer with an exit verdict the model can read without the program's text ([#1369](https://github.com/sokolaidev/maf-extensions/issues/1369))

### Features

* **codeact:** answer with an exit verdict the model can read without the program's text ([#1369](https://github.com/sokolaidev/maf-extensions/issues/1369)) ([882c138](https://github.com/sokolaidev/maf-extensions/commit/882c1384426dcf5c920b5af48d4496c2bac0a25f))
* **core,hyperlight,codeact,tui:** collect isolated Hyperlight output files ([#1344](https://github.com/sokolaidev/maf-extensions/issues/1344)) ([8a2ea67](https://github.com/sokolaidev/maf-extensions/commit/8a2ea67c2da513c1e5dd4efcf3b6d62efef99bfb))


### Fixes

* require the tested agent-framework-core 1.19 floor ([#1346](https://github.com/sokolaidev/maf-extensions/issues/1346)) ([cbbbec5](https://github.com/sokolaidev/maf-extensions/commit/cbbbec501d436cbb6098d6f184a2f60b6c444435))


### Documentation

* clarify package setup, usage and limits ([#1370](https://github.com/sokolaidev/maf-extensions/issues/1370)) ([b0dd379](https://github.com/sokolaidev/maf-extensions/commit/b0dd3791cb18fab0b7c565e327ee872b4620c6f7))

## [0.19.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.18.0...maf-sandbox-codeact-v0.19.0) (2026-09-19)


### ⚠ BREAKING CHANGES

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316))

### Features

* adopt agent-framework-core 1.19, and re-pair every package on maf-sandbox 0.41 ([#1316](https://github.com/sokolaidev/maf-extensions/issues/1316)) ([a1a2dec](https://github.com/sokolaidev/maf-extensions/commit/a1a2dec8ff5bb936d4c044b666b74dd5dc4c9b1b))


### Fixes

* cap the agent-framework-core pairing below 1.19 in the dependents ([#1299](https://github.com/sokolaidev/maf-extensions/issues/1299)) ([4fb3393](https://github.com/sokolaidev/maf-extensions/commit/4fb3393ea4427285a7b6d5699849ec4786ea851e))

## [0.18.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.17.0...maf-sandbox-codeact-v0.18.0) (2026-09-14)


### ⚠ BREAKING CHANGES

* **sandbox:** rename sandbox agent key to agent_id ([#1205](https://github.com/sokolaidev/maf-extensions/issues/1205))
* require agent-framework-core 1.18 across sandbox tools ([#1181](https://github.com/sokolaidev/maf-extensions/issues/1181))

### Features

* **core+codeact:** run CodeAct on Python runtimes with compatible sandbox reuse ([#1199](https://github.com/sokolaidev/maf-extensions/issues/1199)) ([6eca3c9](https://github.com/sokolaidev/maf-extensions/commit/6eca3c9647b9a524984fbac18329ead04fb2a54c))


### Fixes

* require agent-framework-core 1.18 across sandbox tools ([#1181](https://github.com/sokolaidev/maf-extensions/issues/1181)) ([a9feab2](https://github.com/sokolaidev/maf-extensions/commit/a9feab2d0cab0790c25ace3e2c856fca5ce8c93c))
* **sandbox:** rename sandbox agent key to agent_id ([#1205](https://github.com/sokolaidev/maf-extensions/issues/1205)) ([975c134](https://github.com/sokolaidev/maf-extensions/commit/975c1349d02c4f3bab055892bbb90908734a82db))


### Documentation

* remove issue references from package descriptions ([#1257](https://github.com/sokolaidev/maf-extensions/issues/1257)) ([1f2d5a5](https://github.com/sokolaidev/maf-extensions/commit/1f2d5a59b2d3c41e2f07c492905b88ec9f493d33))

## [0.17.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.16.0...maf-sandbox-codeact-v0.17.0) (2026-09-12)


### Features

* **sandbox:** a kind can ask for exclusive admission, and codeact asks for it ([#1134](https://github.com/sokolaidev/maf-extensions/issues/1134)) ([851008d](https://github.com/sokolaidev/maf-extensions/commit/851008d722133a59c8c5869716b2f59cb3e2ffad))


### Documentation

* **codeact:** forwarding a hidden reference is refused, not a free pass ([#1161](https://github.com/sokolaidev/maf-extensions/issues/1161)) ([bc101c7](https://github.com/sokolaidev/maf-extensions/commit/bc101c77e19771efb8dd7a6efce59de24b83160d))
* **codeact:** method names are uppercase tokens, and a lowercase one is refused ([#1156](https://github.com/sokolaidev/maf-extensions/issues/1156)) ([521ad54](https://github.com/sokolaidev/maf-extensions/commit/521ad5406c2cc2260a005a49745af9b05e100106))

## [0.16.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.15.0...maf-sandbox-codeact-v0.16.0) (2026-09-11)


### ⚠ BREAKING CHANGES

* **sandbox:** preserve exec bytes and expose safe text views ([#1100](https://github.com/sokolaidev/maf-extensions/issues/1100))
* **sandbox:** resolve workload paths against backend storage bases ([#1090](https://github.com/sokolaidev/maf-extensions/issues/1090))

### Features

* **sandbox:** preserve exec bytes and expose safe text views ([#1100](https://github.com/sokolaidev/maf-extensions/issues/1100)) ([69daefa](https://github.com/sokolaidev/maf-extensions/commit/69daefaff889f3a31049cdf9dcf6c707fa5ef39a))
* **sandbox:** resolve workload paths against backend storage bases ([#1090](https://github.com/sokolaidev/maf-extensions/issues/1090)) ([1d93a39](https://github.com/sokolaidev/maf-extensions/commit/1d93a39e2dc30a7f6ddc5dba17a4a4fc201ff9e9))

## [0.15.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.14.1...maf-sandbox-codeact-v0.15.0) (2026-09-10)


### ⚠ BREAKING CHANGES

* let core label guidance and weaken results from file reads ([#1054](https://github.com/sokolaidev/maf-extensions/issues/1054))

### Features

* accept method-scoped egress policies and refuse unsupported backends ([#1063](https://github.com/sokolaidev/maf-extensions/issues/1063)) ([39fd53b](https://github.com/sokolaidev/maf-extensions/commit/39fd53b457a301d59a646d815e717b8e61b6d698))
* **codeact:** start every call from a clean sandbox ([#1039](https://github.com/sokolaidev/maf-extensions/issues/1039)) ([9a89bbb](https://github.com/sokolaidev/maf-extensions/commit/9a89bbb24ec213e887d50dc0b8fe17366e3f37da))
* let core label guidance and weaken results from file reads ([#1054](https://github.com/sokolaidev/maf-extensions/issues/1054)) ([afcd44d](https://github.com/sokolaidev/maf-extensions/commit/afcd44d061f94c5d9060de14a6321a7299cc67a3))

## [0.14.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.14.0...maf-sandbox-codeact-v0.14.1) (2026-09-08)


### Fixes

* require maf-sandbox 0.36.0 in the dependents, and admit the 0.36 line ([#1018](https://github.com/sokolaidev/maf-extensions/issues/1018)) ([d58e1ac](https://github.com/sokolaidev/maf-extensions/commit/d58e1ac02d0372e356cf00dbce5fe59c38b35324))

## [0.14.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.13.1...maf-sandbox-codeact-v0.14.0) (2026-09-07)


### Features

* **codeact:** every collection is recorded and every host-tool call names its sandbox ([#959](https://github.com/sokolaidev/maf-extensions/issues/959)) ([a24038d](https://github.com/sokolaidev/maf-extensions/commit/a24038d8dcb3ebd475f485e52007cc0f11baee7f))


### Fixes

* require maf-sandbox 0.35.0 in the packages that use it ([#991](https://github.com/sokolaidev/maf-extensions/issues/991)) ([a0a063e](https://github.com/sokolaidev/maf-extensions/commit/a0a063e2a459d3dbe1599703d5d410410488d032))

## [0.13.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.13.0...maf-sandbox-codeact-v0.13.1) (2026-09-06)


### Fixes

* admit maf-sandbox 0.35 in the dependents' range, and require 0.34 in the samples ([#930](https://github.com/sokolaidev/maf-extensions/issues/930)) ([4293f12](https://github.com/sokolaidev/maf-extensions/commit/4293f1224533f5074eb204321af6824b03268691))

## [0.13.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.12.0...maf-sandbox-codeact-v0.13.0) (2026-09-05)


### ⚠ BREAKING CHANGES

* **codeact:** the withheld route sentence is committed at attach, not just written at the call ([#920](https://github.com/sokolaidev/maf-extensions/issues/920))

### Features

* **codeact:** the withheld route sentence is committed at attach, not just written at the call ([#920](https://github.com/sokolaidev/maf-extensions/issues/920)) ([a2d14cd](https://github.com/sokolaidev/maf-extensions/commit/a2d14cd92312554691be91c83786dadbbbd5d04a))

## [0.12.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.11.0...maf-sandbox-codeact-v0.12.0) (2026-09-05)


### ⚠ BREAKING CHANGES

* both kinds declare untrusted rather than leaving it to a tier neither controls ([#887](https://github.com/sokolaidev/maf-extensions/issues/887))

### Features

* **codeact:** a withheld result names the folder its outputs landed in, not which names landed ([#901](https://github.com/sokolaidev/maf-extensions/issues/901)) ([f00ab8a](https://github.com/sokolaidev/maf-extensions/commit/f00ab8adefd7d4826cb52de0f96bce6a8783809b))


### Fixes

* both kinds declare untrusted rather than leaving it to a tier neither controls ([#887](https://github.com/sokolaidev/maf-extensions/issues/887)) ([3167e8f](https://github.com/sokolaidev/maf-extensions/commit/3167e8f40f2134fc70825f11fa1b9fb4dc89c989))
* **codeact:** a withheld result says only whether the program exited cleanly, never the code or the stream sizes ([#899](https://github.com/sokolaidev/maf-extensions/issues/899)) ([25ffd97](https://github.com/sokolaidev/maf-extensions/commit/25ffd9723620914bfb6cbf56b7b324a230706a59))

## [0.11.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.10.0...maf-sandbox-codeact-v0.11.0) (2026-09-04)


### ⚠ BREAKING CHANGES

* CallerContext.list_files now answers with ListedFile entries. A kind reading store.read directly is unaffected and stays unlabelled; SandboxToolSession.read_file is the surface that carries the label.
* **codeact:** with withhold_guest_output=True, execute_code answers with two Content items rather than one string, and the recovery-route sentence is the second item rather than the last line of the first. A host that reads or asserts on the tool result's text should expect both items; a host that only runs an agent is unaffected.

### Features

* a kind is handed the labels of the files it was named, and reads them as labelled items ([#876](https://github.com/sokolaidev/maf-extensions/issues/876)) ([796e03b](https://github.com/sokolaidev/maf-extensions/commit/796e03bcd4ffc07fa3fd55e7a3e953d204a35e4a))
* a timed-out run's reason for reading no output is an attribute, and a withheld result carries it ([#844](https://github.com/sokolaidev/maf-extensions/issues/844)) ([5698da1](https://github.com/sokolaidev/maf-extensions/commit/5698da16471dcd1c96cc25fc3d6451c016313500))
* **codeact:** the withheld route sentence is its own trusted item, so hiding leaves it readable ([#857](https://github.com/sokolaidev/maf-extensions/issues/857)) ([435be26](https://github.com/sokolaidev/maf-extensions/commit/435be267b53abc856b288f366548511970dd78e8))


### Fixes

* **codeact:** a withheld tool tells the model nothing it writes to stdout or stderr comes back ([#837](https://github.com/sokolaidev/maf-extensions/issues/837)) ([66e0d78](https://github.com/sokolaidev/maf-extensions/commit/66e0d786b92697c2e4bcee286e4a89020496a97c))
* **codeact:** who owns stderr comes from the result, so a merging backend renders correctly too ([#851](https://github.com/sokolaidev/maf-extensions/issues/851)) ([6a1dc0a](https://github.com/sokolaidev/maf-extensions/commit/6a1dc0a7a36f9fc8ef18f9c227512b4cb03dbc1b))


### Documentation

* an undeclared result costs the model's sight of it, not the host's sinks ([#834](https://github.com/sokolaidev/maf-extensions/issues/834)) ([f0b8429](https://github.com/sokolaidev/maf-extensions/commit/f0b8429dc46034a27fbc76725c9cf4de1ef60b73))

## [0.10.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.9.2...maf-sandbox-codeact-v0.10.0) (2026-09-02)


### ⚠ BREAKING CHANGES

* **codeact:** a withheld result declares no source_integrity, since a model-authored program chose its values ([#816](https://github.com/sokolaidev/maf-extensions/issues/816))
* require maf-sandbox 0.30.0 in the dependents and 0.29 in the samples, and admit 0.31 ([#789](https://github.com/sokolaidev/maf-extensions/issues/789))

### Features

* a kind can know which tool call arguments the framework rewrote ([#827](https://github.com/sokolaidev/maf-extensions/issues/827)) ([c83160e](https://github.com/sokolaidev/maf-extensions/commit/c83160ec727f2a94e7facf46e3584a7984407fa6))
* a refusal names a rejected file by its position rather than echoing a value that is not a name ([#818](https://github.com/sokolaidev/maf-extensions/issues/818)) ([5123e52](https://github.com/sokolaidev/maf-extensions/commit/5123e52321766a70d079e26d369116cdf912fbfe))
* require maf-sandbox 0.30.0 in the dependents and 0.29 in the samples, and admit 0.31 ([#789](https://github.com/sokolaidev/maf-extensions/issues/789)) ([670a005](https://github.com/sokolaidev/maf-extensions/commit/670a0055f180c83aae50179055dd84b01bbca0f5))


### Fixes

* a name that landed is not repeated either, and two ways past the bound are closed ([#831](https://github.com/sokolaidev/maf-extensions/issues/831)) ([d430e78](https://github.com/sokolaidev/maf-extensions/commit/d430e7883ef5c1008a964e7d8f3b76bff95b4022))
* **codeact:** a withheld result declares no source_integrity, since a model-authored program chose its values ([#816](https://github.com/sokolaidev/maf-extensions/issues/816)) ([f15c23d](https://github.com/sokolaidev/maf-extensions/commit/f15c23de33f6e860d5415b208a643b45c7370086))
* **codeact:** the call-directory prefix is no longer 13 bytes ([#828](https://github.com/sokolaidev/maf-extensions/issues/828)) ([1d02da6](https://github.com/sokolaidev/maf-extensions/commit/1d02da61cc59654e8692c62e990b2d8554ebb3ec))

## [0.9.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.9.1...maf-sandbox-codeact-v0.9.2) (2026-09-02)


### Documentation

* **sandbox:** an integrity value is a label or a level, and "tier" is retired for it ([#813](https://github.com/sokolaidev/maf-extensions/issues/813)) ([e58ac51](https://github.com/sokolaidev/maf-extensions/commit/e58ac51ba1d7164b2a6dfede698c635a32db4930))

## [0.9.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.9.0...maf-sandbox-codeact-v0.9.1) (2026-09-01)


### Fixes

* every dependent admits maf-sandbox 0.29, and the samples floor on 0.28 ([#779](https://github.com/sokolaidev/maf-extensions/issues/779)) ([71c917a](https://github.com/sokolaidev/maf-extensions/commit/71c917a8d7ae9e253a30cb38e2fb25c393332fc1))

## [0.9.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.8.0...maf-sandbox-codeact-v0.9.0) (2026-09-01)


### Features

* **codeact:** withhold guest stdout/stderr and answer with host-generated text instead ([#771](https://github.com/sokolaidev/maf-extensions/issues/771)) ([008ba38](https://github.com/sokolaidev/maf-extensions/commit/008ba38ed98435ac88c1e98ec4d5476cfbdcac9a))

## [0.8.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.6...maf-sandbox-codeact-v0.8.0) (2026-08-29)


### ⚠ BREAKING CHANGES

* **sandbox:** a spec's identities are its surface's own, not a second declaration ([#720](https://github.com/sokolaidev/maf-extensions/issues/720))
* a scope purge reports what it could not delete ([#681](https://github.com/sokolaidev/maf-extensions/issues/681))

### Features

* a scope purge reports what it could not delete ([#681](https://github.com/sokolaidev/maf-extensions/issues/681)) ([739481d](https://github.com/sokolaidev/maf-extensions/commit/739481df3b7903c7f0015fee81282027666bc1ba))
* **sandbox:** a spec's identities are its surface's own, not a second declaration ([#720](https://github.com/sokolaidev/maf-extensions/issues/720)) ([5f08ca6](https://github.com/sokolaidev/maf-extensions/commit/5f08ca66f40b6460d3e660d4b4080b9ff03b0f56))


### Fixes

* admit maf-sandbox 0.27 in the dependents' range, and require 0.26 in the samples ([#748](https://github.com/sokolaidev/maf-extensions/issues/748)) ([f905461](https://github.com/sokolaidev/maf-extensions/commit/f9054614f061ffacf53abbbc174501f2d5be5a74))
* require maf-sandbox 0.27.0 in the dependents and 0.27 in the samples, and admit 0.28 ([#751](https://github.com/sokolaidev/maf-extensions/issues/751)) ([49d2a75](https://github.com/sokolaidev/maf-extensions/commit/49d2a758f60f3ffd503e5a94ea2b082c4d36ce9e))

## [0.7.6](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.5...maf-sandbox-codeact-v0.7.6) (2026-08-26)


### Fixes

* require maf-sandbox 0.25.0 in the dependents and 0.25 in the samples, and admit 0.26 ([#690](https://github.com/sokolaidev/maf-extensions/issues/690)) ([07f4a03](https://github.com/sokolaidev/maf-extensions/commit/07f4a0316acc74b0dc9a71f15dc4b9be943922bd))

## [0.7.5](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.4...maf-sandbox-codeact-v0.7.5) (2026-08-25)


### Fixes

* **codeact:** carry the host-tool surface on the spec so the router folds it ([#673](https://github.com/sokolaidev/maf-extensions/issues/673)) ([5fdbaf5](https://github.com/sokolaidev/maf-extensions/commit/5fdbaf54ced52f0ea4629cd3d514f24adb09542e))
* **codeact:** use new method names for host tool calls ([#635](https://github.com/sokolaidev/maf-extensions/issues/635)) ([0d424c5](https://github.com/sokolaidev/maf-extensions/commit/0d424c5af74be3d72ac5de0233332fdd632439d2))
* require maf-sandbox 0.24.0 in the dependents and 0.24 in the samples, and admit 0.25 ([#665](https://github.com/sokolaidev/maf-extensions/issues/665)) ([b410d73](https://github.com/sokolaidev/maf-extensions/commit/b410d73ac866f2abd19cf3e550f60f26920d5344))

## [0.7.4](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.3...maf-sandbox-codeact-v0.7.4) (2026-08-24)


### Fixes

* require maf-sandbox 0.22.0 in the dependents and 0.22 in the samples, and admit 0.23 ([#619](https://github.com/sokolaidev/maf-extensions/issues/619)) ([d8e122a](https://github.com/sokolaidev/maf-extensions/commit/d8e122a8f67e710704a4ffa0c11fdbebdaefb84e))
* require maf-sandbox 0.23.1 in the dependents and 0.23 in the samples, and admit 0.24 ([#652](https://github.com/sokolaidev/maf-extensions/issues/652)) ([f03d7f0](https://github.com/sokolaidev/maf-extensions/commit/f03d7f06d48a44079bc53d57337b06c5440870ae))

## [0.7.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.2...maf-sandbox-codeact-v0.7.3) (2026-08-23)


### Fixes

* **codeact:** fold the carries-out flag into sandbox_tool_declarations, now that its core is published ([#604](https://github.com/sokolaidev/maf-extensions/issues/604)) ([86a3e93](https://github.com/sokolaidev/maf-extensions/commit/86a3e93e35d6a1325bf91a014694f4df77248657))
* **codeact:** require the maf-sandbox release that added also_carries_out ([#583](https://github.com/sokolaidev/maf-extensions/issues/583)) ([2eac114](https://github.com/sokolaidev/maf-extensions/commit/2eac11451ef4653f6a8a4423c36ae7a2f68a1f09))
* require maf-sandbox 0.21.0 in the dependents and 0.21 in the samples, and admit 0.22 ([#596](https://github.com/sokolaidev/maf-extensions/issues/596)) ([1028a57](https://github.com/sokolaidev/maf-extensions/commit/1028a57e16d2fe5cb3aa0b3b948680e52fce90c3))

## [0.7.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.1...maf-sandbox-codeact-v0.7.2) (2026-08-22)


### Fixes

* **codeact:** fold the host-tool carries-out flag into sandbox_tool_declarations ([#582](https://github.com/sokolaidev/maf-extensions/issues/582)) ([7a04597](https://github.com/sokolaidev/maf-extensions/commit/7a04597a893a63a2500efb1605025c8a0ed157f6))
* require maf-sandbox 0.20.0 in the dependents and 0.20 in the samples, and admit 0.21 ([#564](https://github.com/sokolaidev/maf-extensions/issues/564)) ([727af26](https://github.com/sokolaidev/maf-extensions/commit/727af26c6db27a0de11a901d531f7183fda8426d))


### Reverts

* **codeact:** fold the host-tool carries-out flag into sandbox_tool_declarations ([#592](https://github.com/sokolaidev/maf-extensions/issues/592)) ([f533fe2](https://github.com/sokolaidev/maf-extensions/commit/f533fe22050a5eeae3e9b894d2fa833dabd6728a))

## [0.7.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.7.0...maf-sandbox-codeact-v0.7.1) (2026-08-22)


### Documentation

* restructure the sandbox documentation into a decided design and a research pipeline ([#527](https://github.com/sokolaidev/maf-extensions/issues/527)) ([4331f9c](https://github.com/sokolaidev/maf-extensions/commit/4331f9c238caa5e1b1f41b35ee29779d6b1ec17a))
* say what the 0.19 egress change breaks, and what to do about it ([#543](https://github.com/sokolaidev/maf-extensions/issues/543)) ([4b736de](https://github.com/sokolaidev/maf-extensions/commit/4b736de3368feb7fca0ffe36f2b607214d376d44))

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.6.1...maf-sandbox-codeact-v0.7.0) (2026-08-21)


### ⚠ BREAKING CHANGES

* backends declare egress_modes and kinds run a chosen egress mode ([#530](https://github.com/sokolaidev/maf-extensions/issues/530))

### Features

* backends declare egress_modes and kinds run a chosen egress mode ([#530](https://github.com/sokolaidev/maf-extensions/issues/530)) ([cc9a85f](https://github.com/sokolaidev/maf-extensions/commit/cc9a85f3155235e7a73fb5a14fcc79b696d37bd5))


### Fixes

* require maf-sandbox 0.19.0 in the dependents and 0.19 in the samples, and admit 0.20 ([#540](https://github.com/sokolaidev/maf-extensions/issues/540)) ([ae825c2](https://github.com/sokolaidev/maf-extensions/commit/ae825c2c8fd5e105402470c788b24371a77efa7c))

## [0.6.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.6.0...maf-sandbox-codeact-v0.6.1) (2026-08-21)


### Fixes

* **codeact:** a timeout no longer claims the program is still running ([#511](https://github.com/sokolaidev/maf-extensions/issues/511)) ([7bc3cd3](https://github.com/sokolaidev/maf-extensions/commit/7bc3cd322f989ac2c0991043ed97871928324129))
* **kinds:** wire kinds to framework-owned call directories ([#500](https://github.com/sokolaidev/maf-extensions/issues/500)) ([91fd4d1](https://github.com/sokolaidev/maf-extensions/commit/91fd4d18b3ef9dff5223713d26e78614eb847fb7))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.5.1...maf-sandbox-codeact-v0.6.0) (2026-08-20)


### ⚠ BREAKING CHANGES

* Sandbox.write_file now requires the keyword-only working_directory argument and refuses paths that escape it, pass through symlinked parents, target symlinks, or name the working directory itself.

### Features

* require a working directory for write_file and refuse paths that escape it ([#488](https://github.com/sokolaidev/maf-extensions/issues/488)) ([49795fa](https://github.com/sokolaidev/maf-extensions/commit/49795fa78a968451eef55fe27cd8784106f4ccc3))


### Fixes

* require maf-sandbox 0.18.0 in the dependents and 0.18 in the samples, and admit 0.19 ([#494](https://github.com/sokolaidev/maf-extensions/issues/494)) ([dd12d77](https://github.com/sokolaidev/maf-extensions/commit/dd12d7745b526052268b2124803e549b1e8c3d7f))

## [0.5.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.5.0...maf-sandbox-codeact-v0.5.1) (2026-08-19)


### Fixes

* require maf-sandbox 0.17.0 in the dependents and 0.17 in the samples, and admit 0.18 ([#472](https://github.com/sokolaidev/maf-extensions/issues/472)) ([dffd936](https://github.com/sokolaidev/maf-extensions/commit/dffd936ed3cb3c6a49d1dce0776ba321ee4d1dda))


### Documentation

* **samples:** a program in a sandbox calling back into the host, measured ([#433](https://github.com/sokolaidev/maf-extensions/issues/433)) ([23ba28a](https://github.com/sokolaidev/maf-extensions/commit/23ba28a50bfbed95df48bc81d03f0d63c9dfb014))
* two backends declare HOST_TOOLS, so stop saying none does ([#426](https://github.com/sokolaidev/maf-extensions/issues/426)) ([ca38e5c](https://github.com/sokolaidev/maf-extensions/commit/ca38e5ccfbb6d937fce3663b7aa6be6a3e528c35))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.4.3...maf-sandbox-codeact-v0.5.0) (2026-08-17)


### Features

* **codeact:** a host can open named endpoints to a program, in two lists with different owners ([#420](https://github.com/sokolaidev/maf-extensions/issues/420)) ([d491728](https://github.com/sokolaidev/maf-extensions/commit/d491728ac260be20ff84aa5ab4518ee607ca14d0))
* **codeact:** a host-tool registry the program can call out to, refused until a backend serves it ([#373](https://github.com/sokolaidev/maf-extensions/issues/373)) ([5e7a253](https://github.com/sokolaidev/maf-extensions/commit/5e7a253d75d8d9d3ec63e2844a900eee337a67d1))


### Bug Fixes

* **codeact:** a reserved-name refusal names the file it collides with, and whether this tool writes or reads it ([#401](https://github.com/sokolaidev/maf-extensions/issues/401)) ([86506ae](https://github.com/sokolaidev/maf-extensions/commit/86506ae2191798bc77ce4fcb74d28ea3bcb2700c))
* require maf-sandbox 0.16.0 in the dependents and 0.16 in the samples, and admit 0.17 ([#386](https://github.com/sokolaidev/maf-extensions/issues/386)) ([7133401](https://github.com/sokolaidev/maf-extensions/commit/713340192dbc710c9c18f498a6615fc401332682))

## [0.4.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.4.2...maf-sandbox-codeact-v0.4.3) (2026-08-16)


### Bug Fixes

* admit maf-sandbox 0.16 in the dependents' range ([#358](https://github.com/sokolaidev/maf-extensions/issues/358)) ([0851c47](https://github.com/sokolaidev/maf-extensions/commit/0851c472294210956a53a670a5f324434d32bcd1))

## [0.4.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.4.1...maf-sandbox-codeact-v0.4.2) (2026-08-14)


### Bug Fixes

* admit maf-sandbox 0.15 in the dependents' range ([#335](https://github.com/sokolaidev/maf-extensions/issues/335)) ([fc2ad7c](https://github.com/sokolaidev/maf-extensions/commit/fc2ad7c4f24edaa1a4b1c4501056195525de41b5))

## [0.4.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.4.0...maf-sandbox-codeact-v0.4.1) (2026-08-14)


### Bug Fixes

* admit maf-sandbox 0.14 in the dependents' range ([#316](https://github.com/sokolaidev/maf-extensions/issues/316)) ([c3777f0](https://github.com/sokolaidev/maf-extensions/commit/c3777f079ada6d6ee11502170e383513d54c6972))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.3.0...maf-sandbox-codeact-v0.4.0) (2026-08-14)


### Features

* consolidate every work_dir onto /maf-sandbox/work ([#267](https://github.com/sokolaidev/maf-extensions/issues/267)) ([0f5c6c2](https://github.com/sokolaidev/maf-extensions/commit/0f5c6c2a91e611fbf58927618f848887cb2bc683))


### Bug Fixes

* require maf-sandbox 0.12.0 and admit 0.13 in the dependents' range ([#252](https://github.com/sokolaidev/maf-extensions/issues/252)) ([fb92562](https://github.com/sokolaidev/maf-extensions/commit/fb925620a4d6ad844512f34444bfafe04e81e827))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.2.3...maf-sandbox-codeact-v0.3.0) (2026-08-12)


### ⚠ BREAKING CHANGES

* "workspace" is gone from the public vocabulary; rename at the call site. `WorkspaceContext` is now `CallerContext`, and `make_workspace_context` is `make_caller_context` — whose first parameter is `list_files` rather than `store_walker`. `bicep_validate_tool` and `execute_code_tool` take `file_store=` where they took `workspace_store=`. `maf_sandbox_bicep.safe_workspace_path` is `safe_listed_path`. `work_dir` and `working_directory` are unchanged: they name the guest's working directory and were never this concept.

### Features

* retire "workspace" from the vocabulary — CallerContext, file_store, list_files ([#240](https://github.com/sokolaidev/maf-extensions/issues/240)) ([e746982](https://github.com/sokolaidev/maf-extensions/commit/e746982d42707e6c4599ba1ec927797b25d360e8))


### Bug Fixes

* require maf-sandbox 0.11.0 and admit 0.12 in the dependents' range ([#244](https://github.com/sokolaidev/maf-extensions/issues/244)) ([0968308](https://github.com/sokolaidev/maf-extensions/commit/096830831e4a5b0742206cdff8869ab0f3e4694c))

## [0.2.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.2.2...maf-sandbox-codeact-v0.2.3) (2026-08-12)


### Bug Fixes

* require maf-sandbox 0.10.0 and admit 0.11 in the dependents' range ([#231](https://github.com/sokolaidev/maf-extensions/issues/231)) ([353c1b3](https://github.com/sokolaidev/maf-extensions/commit/353c1b34f8c2d1d8f5f32dfa260913c27d50ab60))

## [0.2.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.2.1...maf-sandbox-codeact-v0.2.2) (2026-08-12)


### Bug Fixes

* admit maf-sandbox 0.10 in the dependents' range ([#219](https://github.com/sokolaidev/maf-extensions/issues/219)) ([f0b3f94](https://github.com/sokolaidev/maf-extensions/commit/f0b3f942f132cefeb35e4b2d90b98765d2905ffc))

## [0.2.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.2.0...maf-sandbox-codeact-v0.2.1) (2026-08-11)


### Bug Fixes

* require maf-sandbox 0.8.0 and admit 0.9 in the dependents' range ([#194](https://github.com/sokolaidev/maf-extensions/issues/194)) ([cedc67c](https://github.com/sokolaidev/maf-extensions/commit/cedc67c504ec7785543222120ed08a56ad28062d))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.1.3...maf-sandbox-codeact-v0.2.0) (2026-08-11)


### Features

* a workspace channel for CodeAct — files in, and outputs a portable backend can serve ([#158](https://github.com/sokolaidev/maf-extensions/issues/158)) ([322c579](https://github.com/sokolaidev/maf-extensions/commit/322c579fc8fa2a951af6777ada900d09cf30252f))

## [0.1.3](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.1.2...maf-sandbox-codeact-v0.1.3) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.8 in the dependents' range ([#179](https://github.com/sokolaidev/maf-extensions/issues/179)) ([8918fe8](https://github.com/sokolaidev/maf-extensions/commit/8918fe8dec6e7f076d448ae521c8a07634f5aa02))

## [0.1.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.1.1...maf-sandbox-codeact-v0.1.2) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.7 in the dependents' range ([#157](https://github.com/sokolaidev/maf-extensions/issues/157)) ([cb4d296](https://github.com/sokolaidev/maf-extensions/commit/cb4d296aa9b5af26a207f16632b63ec6640bbace))
* require maf-sandbox 0.7.0 in the packages that use it ([#170](https://github.com/sokolaidev/maf-extensions/issues/170)) ([4236d7c](https://github.com/sokolaidev/maf-extensions/commit/4236d7c9ab7086f7f0a4fa59771eb9d61f6eb04e))

## [0.1.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.1.0...maf-sandbox-codeact-v0.1.1) (2026-08-11)


### Bug Fixes

* admit maf-sandbox 0.6.0 in the dependents' range ([#150](https://github.com/sokolaidev/maf-extensions/issues/150)) ([f2e2ca1](https://github.com/sokolaidev/maf-extensions/commit/f2e2ca13d447f5885dc6d2b2d0b8d2f3e5bbb206))

## [0.1.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-codeact-v0.0.1...maf-sandbox-codeact-v0.1.0) (2026-08-10)


### Features

* maf-sandbox-codeact — run agent-written Python in a sandbox, on any backend ([#97](https://github.com/sokolaidev/maf-extensions/issues/97)) ([f13b051](https://github.com/sokolaidev/maf-extensions/commit/f13b0515699e1239623a0969ed811d74483b2fbe))

## Changelog

All notable changes to `maf-sandbox-codeact` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this project has not yet reached a stable API, so every release before `1.0.0` may include breaking changes.
