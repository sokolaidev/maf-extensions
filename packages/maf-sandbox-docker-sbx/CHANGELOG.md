# Changelog

## [0.12.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.11.0...maf-sandbox-docker-sbx-v0.12.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))


### Fixes

* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.11.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.10.1...maf-sandbox-docker-sbx-v0.11.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.10.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.10.0...maf-sandbox-docker-sbx-v0.10.1) (2026-12-03)


### Fixes

* **docker-sbx:** report a lapsed Docker login before checking SSH forwarding ([#3143](https://github.com/sokolaidev/maf-extensions/issues/3143)) ([9c5b40c](https://github.com/sokolaidev/maf-extensions/commit/9c5b40cc8e86733dce95c726044ba0391cbe2344))

## [0.10.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.9.1...maf-sandbox-docker-sbx-v0.10.0) (2026-11-21)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))

## [0.9.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.9.0...maf-sandbox-docker-sbx-v0.9.1) (2026-11-20)


### Fixes

* admit the maf-sandbox 0.54 line in the ten dependents still capped below it ([#2713](https://github.com/sokolaidev/maf-extensions/issues/2713)) ([2d461f6](https://github.com/sokolaidev/maf-extensions/commit/2d461f6cee586245d98d6ebe6e714023680ab1fe))
* require maf-sandbox 0.54.0 in the packages that use it ([#2730](https://github.com/sokolaidev/maf-extensions/issues/2730)) ([7182993](https://github.com/sokolaidev/maf-extensions/commit/71829930236e8235dac89b0091517065014e3029))

## [0.9.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.8.2...maf-sandbox-docker-sbx-v0.9.0) (2026-11-08)


### Features

* run per-call Azure pricing on Bubblewrap and Docker Sandboxes ([#2546](https://github.com/sokolaidev/maf-extensions/issues/2546)) ([041c782](https://github.com/sokolaidev/maf-extensions/commit/041c782fad322769c4e487f8f01bb05e44cec6e6))

## [0.8.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.8.1...maf-sandbox-docker-sbx-v0.8.2) (2026-11-04)


### Fixes

* require maf-sandbox 0.53.0 in the dependents, and admit the 0.53 line ([#2440](https://github.com/sokolaidev/maf-extensions/issues/2440)) ([333e291](https://github.com/sokolaidev/maf-extensions/commit/333e29138ca2f87782f488b89d8664a2a764a341))

## [0.8.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.8.0...maf-sandbox-docker-sbx-v0.8.1) (2026-10-29)


### Fixes

* require maf-sandbox 0.52.0 in the packages that use it ([#2278](https://github.com/sokolaidev/maf-extensions/issues/2278)) ([8f00f9d](https://github.com/sokolaidev/maf-extensions/commit/8f00f9df3baf5859ed032d8e7e7a75eb2a3bffdc))

## [0.8.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.7.0...maf-sandbox-docker-sbx-v0.8.0) (2026-10-29)


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.6.1...maf-sandbox-docker-sbx-v0.7.0) (2026-10-19)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))


### Fixes

* require maf-sandbox 0.51.0 in the packages that use it ([#2035](https://github.com/sokolaidev/maf-extensions/issues/2035)) ([a53ca06](https://github.com/sokolaidev/maf-extensions/commit/a53ca06dd391f42361b016f9764db3df124554c0))

## [0.6.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.6.0...maf-sandbox-docker-sbx-v0.6.1) (2026-10-15)


### Fixes

* **docker-sbx:** support sbx v0.48 listings and sandbox creation ([#1953](https://github.com/sokolaidev/maf-extensions/issues/1953)) ([765c811](https://github.com/sokolaidev/maf-extensions/commit/765c811fef945848774658545dde20a70fd5226d))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.5.1...maf-sandbox-docker-sbx-v0.6.0) (2026-10-14)


### Features

* support MAF 1.21 across sandbox and compaction packages ([#1900](https://github.com/sokolaidev/maf-extensions/issues/1900)) ([ff70c0d](https://github.com/sokolaidev/maf-extensions/commit/ff70c0da983032c8aa6efcdeaa4f586183ffddec))


### Fixes

* require maf-sandbox 0.50.0 in the dependents, and admit the 0.50 line ([#1926](https://github.com/sokolaidev/maf-extensions/issues/1926)) ([60be5e5](https://github.com/sokolaidev/maf-extensions/commit/60be5e5346122be47ce8ff80d6108c97b8102c78))

## [0.5.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.5.0...maf-sandbox-docker-sbx-v0.5.1) (2026-10-06)


### Fixes

* require maf-sandbox 0.48.0 in the dependents, and admit the 0.48 line ([#1747](https://github.com/sokolaidev/maf-extensions/issues/1747)) ([0926d2f](https://github.com/sokolaidev/maf-extensions/commit/0926d2f4a6944e2755a82ce187ef219ee227192b))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.4.2...maf-sandbox-docker-sbx-v0.5.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* select backend-owned program channels and confirm host-tool delivery ([#1664](https://github.com/sokolaidev/maf-extensions/issues/1664))

### Features

* select backend-owned program channels and confirm host-tool delivery ([#1664](https://github.com/sokolaidev/maf-extensions/issues/1664)) ([5d09f66](https://github.com/sokolaidev/maf-extensions/commit/5d09f6670aeddc8569ad5ce79d8c2e7f2c17b7d5))
* support host tools in Docker Sandboxes with per-run activity guards ([#1635](https://github.com/sokolaidev/maf-extensions/issues/1635)) ([2344c81](https://github.com/sokolaidev/maf-extensions/commit/2344c8115977fe3b429241055a6a48b4c0a440c4))

## [0.4.2](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.4.1...maf-sandbox-docker-sbx-v0.4.2) (2026-10-01)


### Fixes

* require maf-sandbox 0.46.0 in the dependents, and admit the 0.46 line ([#1619](https://github.com/sokolaidev/maf-extensions/issues/1619)) ([868fb2d](https://github.com/sokolaidev/maf-extensions/commit/868fb2d457409ccf099052333d473598db290f84))


### Documentation

* **docker-sbx:** record verified backend delivery and remaining validation ([#1616](https://github.com/sokolaidev/maf-extensions/issues/1616)) ([dd358f3](https://github.com/sokolaidev/maf-extensions/commit/dd358f3a9fbd6adafd8552f282fa238d1447cc14))

## [0.4.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.4.0...maf-sandbox-docker-sbx-v0.4.1) (2026-10-01)


### Documentation

* document closed egress for Docker Sandboxes ([#1606](https://github.com/sokolaidev/maf-extensions/issues/1606)) ([5b70026](https://github.com/sokolaidev/maf-extensions/commit/5b70026dda8fb1ca68ce49f6a7a79caf5f3d5b04))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.3.0...maf-sandbox-docker-sbx-v0.4.0) (2026-09-30)


### Features

* **docker-sbx:** serve Egress.ALLOWLIST with host, method and path rules, refusing hosts whose global rules or secrets would widen it ([#1583](https://github.com/sokolaidev/maf-extensions/issues/1583)) ([ce73a18](https://github.com/sokolaidev/maf-extensions/commit/ce73a18c372715553ad297be7b722ddb0093a7cf))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.2.1...maf-sandbox-docker-sbx-v0.3.0) (2026-09-29)


### Features

* **docker-sbx:** serve exec_bounded, so Deep Agents and other callers can set their own output budget ([#1576](https://github.com/sokolaidev/maf-extensions/issues/1576)) ([0090ebe](https://github.com/sokolaidev/maf-extensions/commit/0090ebeb85b89c24d38a378193c5ac35002198e0))


### Fixes

* **docker-sbx:** name the unshare options an image needs instead of a util-linux version ([#1574](https://github.com/sokolaidev/maf-extensions/issues/1574)) ([ddeceb2](https://github.com/sokolaidev/maf-extensions/commit/ddeceb24267625dd15e929a9d4828d909cf0b7f1))

## [0.2.1](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.2.0...maf-sandbox-docker-sbx-v0.2.1) (2026-09-28)


### Fixes

* require maf-sandbox 0.45.0 in the dependents, and admit the 0.45 line ([#1546](https://github.com/sokolaidev/maf-extensions/issues/1546)) ([2c01a73](https://github.com/sokolaidev/maf-extensions/commit/2c01a738790c4ea2ba452c250715226916c20d20))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-sandbox-docker-sbx-v0.1.0...maf-sandbox-docker-sbx-v0.2.0) (2026-09-27)


### ⚠ BREAKING CHANGES

* **docker-sbx:** serve any template by binding the workspace in each command's own namespace, which leaves commands without sudo ([#1533](https://github.com/sokolaidev/maf-extensions/issues/1533))

### Fixes

* **docker-sbx:** serve any template by binding the workspace in each command's own namespace, which leaves commands without sudo ([#1533](https://github.com/sokolaidev/maf-extensions/issues/1533)) ([92daa48](https://github.com/sokolaidev/maf-extensions/commit/92daa4889e2481f8098b9997870efc763ad1dc07))


### Documentation

* **docker-sbx:** record the Linux live results, where the guest makes links the file plane never follows ([#1505](https://github.com/sokolaidev/maf-extensions/issues/1505)) ([b45566b](https://github.com/sokolaidev/maf-extensions/commit/b45566ba6134a4d7cb3215ce7f28222b1fd26ece))

## 0.1.0 (2026-09-26)


### Features

* **docker-sbx:** add a Docker Sandboxes backend that serves a local microVM at the MICROVM floor ([#1447](https://github.com/sokolaidev/maf-extensions/issues/1447)) ([3afefb2](https://github.com/sokolaidev/maf-extensions/commit/3afefb25912db6aa2c23832d97a15031d9ab4b89))


### Fixes

* require maf-sandbox 0.44.0 in the dependents, and admit the 0.44 line ([#1489](https://github.com/sokolaidev/maf-extensions/issues/1489)) ([90e5f6f](https://github.com/sokolaidev/maf-extensions/commit/90e5f6f04f87b18799536401eaab8b2e676be2af))
