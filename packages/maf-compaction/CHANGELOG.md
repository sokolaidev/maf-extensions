# Changelog

## [0.48.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.48.3...maf-compaction-v0.48.4) (2027-01-02)


### Documentation

* **maf-compaction:** say that a record dropped near the budget does not come back ([#3828](https://github.com/sokolaidev/maf-extensions/issues/3828)) ([4d0d195](https://github.com/sokolaidev/maf-extensions/commit/4d0d19541783ffc3dbf3ff48ae965407ec7bb507))

## [0.48.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.48.2...maf-compaction-v0.48.3) (2027-01-01)


### Fixes

* **maf-compaction:** let a host's call-again notice name a saved copy of the result ([#3815](https://github.com/sokolaidev/maf-extensions/issues/3815)) ([c50e7a1](https://github.com/sokolaidev/maf-extensions/commit/c50e7a19d6e3beb029c47dcfe96d2614e5defc96))

## [0.48.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.48.1...maf-compaction-v0.48.2) (2026-12-31)


### Fixes

* **maf-compaction:** keep text in a tool result from being recorded as another call's ([#3792](https://github.com/sokolaidev/maf-extensions/issues/3792)) ([04ab206](https://github.com/sokolaidev/maf-extensions/commit/04ab2061383686f0a4f020865ba207a1ba1ccd2e))

## [0.48.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.48.0...maf-compaction-v0.48.1) (2026-12-31)


### Fixes

* **maf-compaction:** tell the summarizer which values its tool record must keep, and stop counting line numbers ([#3788](https://github.com/sokolaidev/maf-extensions/issues/3788)) ([0e8ef74](https://github.com/sokolaidev/maf-extensions/commit/0e8ef74dd784fbb6d3996b67eb196e282bd3912a))


### Performance

* **maf-compaction:** skip the end-of-run stored pass when a host that rebuilds its history has nothing to gain from it ([#3787](https://github.com/sokolaidev/maf-extensions/issues/3787)) ([f60d037](https://github.com/sokolaidev/maf-extensions/commit/f60d037571411e9f721ec169b98c83241f6a30e5))

## [0.48.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.47.2...maf-compaction-v0.48.0) (2026-12-30)


### Features

* **maf-compaction:** a record merge is told which values it must keep ([#3778](https://github.com/sokolaidev/maf-extensions/issues/3778)) ([5206525](https://github.com/sokolaidev/maf-extensions/commit/52065258b08ec5e09f1e6d3dc791e013f48f25d1))


### Fixes

* **maf-compaction:** choose a turn's user summaries as if the run had added no user message ([#3780](https://github.com/sokolaidev/maf-extensions/issues/3780)) ([a2f2f2c](https://github.com/sokolaidev/maf-extensions/commit/a2f2f2ce413a195b4b9f9c4230d5c95a7c2c0f11))

## [0.47.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.47.1...maf-compaction-v0.47.2) (2026-12-30)


### Performance

* **maf-compaction:** a walk applies a merge from the record layout it was found in ([#3777](https://github.com/sokolaidev/maf-extensions/issues/3777)) ([6574a9e](https://github.com/sokolaidev/maf-extensions/commit/6574a9e8a44416ad4f6eeb439f1c9565bc0cddc8))
* **maf-compaction:** a walk skips a merge while another record stands between its own ([#3775](https://github.com/sokolaidev/maf-extensions/issues/3775)) ([ccfbe9a](https://github.com/sokolaidev/maf-extensions/commit/ccfbe9afd7604d82c135080394d72dae5d2a645c))

## [0.47.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.47.0...maf-compaction-v0.47.1) (2026-12-29)


### Performance

* **maf-compaction:** a walk counts what shedding put on a copy of the list only when it keeps the copy ([#3765](https://github.com/sokolaidev/maf-extensions/issues/3765)) ([085a1a4](https://github.com/sokolaidev/maf-extensions/commit/085a1a4505870010af628607191d685f6ad9de12))
* **maf-compaction:** a walk skips a repeated merge on a list that already holds its record ([#3766](https://github.com/sokolaidev/maf-extensions/issues/3766)) ([379bc3d](https://github.com/sokolaidev/maf-extensions/commit/379bc3d5a32e016ff734c2a40c1537cf3d853f03))

## [0.47.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.46.4...maf-compaction-v0.47.0) (2026-12-29)


### Features

* **maf-compaction:** renew a background worker's prompt-judging budget at each of its rounds ([#3762](https://github.com/sokolaidev/maf-extensions/issues/3762)) ([369e63b](https://github.com/sokolaidev/maf-extensions/commit/369e63b28f11ae0bd8dbe8ed703b3eac2ed2ac1d))

## [0.46.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.46.3...maf-compaction-v0.46.4) (2026-12-29)


### Fixes

* **maf-compaction:** a phase under background merging no longer restores the snapshot its cached stack wrote itself ([#3761](https://github.com/sokolaidev/maf-extensions/issues/3761)) ([b082c6b](https://github.com/sokolaidev/maf-extensions/commit/b082c6bcd370fa41471abfc4951f67b44a23d13c))
* **maf-compaction:** put a set-aside record with no place back before the newest request ([#3757](https://github.com/sokolaidev/maf-extensions/issues/3757)) ([19ee7d1](https://github.com/sokolaidev/maf-extensions/commit/19ee7d12a30182803b667cb83e57936c14ccc79b))


### Performance

* **maf-compaction:** a walk skips a merge that a later merge repeats ([#3758](https://github.com/sokolaidev/maf-extensions/issues/3758)) ([437a5df](https://github.com/sokolaidev/maf-extensions/commit/437a5df735b32f2df5ce4d7179a0790b92592201))

## [0.46.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.46.2...maf-compaction-v0.46.3) (2026-12-28)


### Fixes

* **maf-compaction:** empty the pass's coverage sources and handed-form notes when they end ([#3744](https://github.com/sokolaidev/maf-extensions/issues/3744)) ([0c35f9f](https://github.com/sokolaidev/maf-extensions/commit/0c35f9f28b2152b56d8c61cd3eef2ffec5226903))
* **maf-compaction:** keep the carried view and the verdict when a background judge answers between phases ([#3747](https://github.com/sokolaidev/maf-extensions/issues/3747)) ([ad3fe16](https://github.com/sokolaidev/maf-extensions/commit/ad3fe16da9621239a6acdc37b8976b8f20657ee1))
* **maf-compaction:** put a set-aside record back before what followed a rebuilt note ([#3748](https://github.com/sokolaidev/maf-extensions/issues/3748)) ([b6e6e1c](https://github.com/sokolaidev/maf-extensions/commit/b6e6e1c9c2be75ebaf6382ff84909b51bca40465))

## [0.46.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.46.1...maf-compaction-v0.46.2) (2026-12-28)


### Fixes

* **maf-compaction:** find a record edit kept without a window key by its records ([#3728](https://github.com/sokolaidev/maf-extensions/issues/3728)) ([37292e1](https://github.com/sokolaidev/maf-extensions/commit/37292e1418b658bfab931b8448dd30a11a64fb0b))
* **maf-compaction:** stop a view at the turn's handed sources after a restored snapshot released it mid-turn ([#3738](https://github.com/sokolaidev/maf-extensions/issues/3738)) ([0cf6d42](https://github.com/sokolaidev/maf-extensions/commit/0cf6d42d16b892cefc55acbb6b37e17f609b0afa))
* **maf-compaction:** take in a held record write whose source the superseded-resource stage replaced since ([#3739](https://github.com/sokolaidev/maf-extensions/issues/3739)) ([dc6d007](https://github.com/sokolaidev/maf-extensions/commit/dc6d00756f3428abb3595f3e1d3bbc0eee3a4c80))

## [0.46.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.46.0...maf-compaction-v0.46.1) (2026-12-27)


### Fixes

* **maf-compaction:** say why a record edit a pass tried was not found ([#3723](https://github.com/sokolaidev/maf-extensions/issues/3723)) ([0917f23](https://github.com/sokolaidev/maf-extensions/commit/0917f23415f41ae1495920a73eb5cf11bf7e8642))

## [0.46.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.45.0...maf-compaction-v0.46.0) (2026-12-27)


### Features

* **maf-compaction:** name the record edits a pass tried and did not find ([#3714](https://github.com/sokolaidev/maf-extensions/issues/3714)) ([b18d5e7](https://github.com/sokolaidev/maf-extensions/commit/b18d5e74ddca8ec82bf4ad20205d2f6c6d008809))
* **maf-compaction:** the value-free report carries each oversize group's size ([#3716](https://github.com/sokolaidev/maf-extensions/issues/3716)) ([ea1fdbc](https://github.com/sokolaidev/maf-extensions/commit/ea1fdbc9775469cace8e99e8a3d294e469cb67d7))

## [0.45.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.44.5...maf-compaction-v0.45.0) (2026-12-26)


### Features

* **maf-compaction:** an observing prompt policy reuses answered summarizer requests ([#3705](https://github.com/sokolaidev/maf-extensions/issues/3705)) ([a10f656](https://github.com/sokolaidev/maf-extensions/commit/a10f6564e655c083e94ab0da4cd58dcc73ef937b))


### Performance

* **maf-compaction:** a walk skips a record edit whose records an over-budget pass dropped ([#3703](https://github.com/sokolaidev/maf-extensions/issues/3703)) ([7be88b1](https://github.com/sokolaidev/maf-extensions/commit/7be88b1def9f3cf150287ec49166ea9f21993bd9))

## [0.44.5](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.44.4...maf-compaction-v0.44.5) (2026-12-26)


### Fixes

* **maf-compaction:** a kept record merge is found again after a tool result between its records is rewritten ([#3698](https://github.com/sokolaidev/maf-extensions/issues/3698)) ([07cf0e5](https://github.com/sokolaidev/maf-extensions/commit/07cf0e5b03cfb8d71c0fe3866d072155433eef5b))
* **maf-compaction:** restoring the session snapshot leaves a judged background merge current ([#3701](https://github.com/sokolaidev/maf-extensions/issues/3701)) ([7934e83](https://github.com/sokolaidev/maf-extensions/commit/7934e836e3509d1d27554f602aefa6bc914c1883))

## [0.44.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.44.3...maf-compaction-v0.44.4) (2026-12-25)


### Fixes

* **compaction:** a foreground pass no longer discards a background record merge's prompt judgment ([#3696](https://github.com/sokolaidev/maf-extensions/issues/3696)) ([6a0266d](https://github.com/sokolaidev/maf-extensions/commit/6a0266d7727d491e3e99f02efd35a1c1d2511d24))

## [0.44.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.44.2...maf-compaction-v0.44.3) (2026-12-25)


### Fixes

* **compaction:** keep background record merges in the context of the run that started them ([#3686](https://github.com/sokolaidev/maf-extensions/issues/3686)) ([90c3855](https://github.com/sokolaidev/maf-extensions/commit/90c38553b7f5cb3df62d75add3e3ee01c191d54a))
* **compaction:** replay records saved under occurrence IDs after an upgrade ([#3685](https://github.com/sokolaidev/maf-extensions/issues/3685)) ([bdcc296](https://github.com/sokolaidev/maf-extensions/commit/bdcc2962ba3f776265a3dae587aab37a1c366623))


### Performance

* **maf-compaction:** read a record edit's member bounds without copying each excluded message ([#3692](https://github.com/sokolaidev/maf-extensions/issues/3692)) ([66c670b](https://github.com/sokolaidev/maf-extensions/commit/66c670bfc3819a374ec75db7172965d85aa50a48))

## [0.44.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.44.1...maf-compaction-v0.44.2) (2026-12-24)


### Fixes

* **compaction:** drop on to over_budget_target_fraction after a crossing the record band's notices fit ([#3683](https://github.com/sokolaidev/maf-extensions/issues/3683)) ([ee04226](https://github.com/sokolaidev/maf-extensions/commit/ee04226522e38b9cd75039cb8844133da0b675c8))

## [0.44.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.44.0...maf-compaction-v0.44.1) (2026-12-24)


### Fixes

* **compaction:** drop records on to over_budget_target_fraction once a step started over the budget ([#3676](https://github.com/sokolaidev/maf-extensions/issues/3676)) ([a0e125a](https://github.com/sokolaidev/maf-extensions/commit/a0e125a9cba56642bea6ef24506ba716d8a1424f))
* **maf-compaction:** match written records and held writes on a rebuilt next-turn list ([#3678](https://github.com/sokolaidev/maf-extensions/issues/3678)) ([96d29e8](https://github.com/sokolaidev/maf-extensions/commit/96d29e8aaf52119051b4bd601ba04b2c573f0d35))

## [0.44.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.43.0...maf-compaction-v0.44.0) (2026-12-23)


### Features

* **maf-compaction:** count in the pass line what the walks of the record edits did ([#3636](https://github.com/sokolaidev/maf-extensions/issues/3636)) ([c970c7f](https://github.com/sokolaidev/maf-extensions/commit/c970c7fbf1ca2124407c4e2d4e03d5390117e87c))
* **maf-compaction:** drop over-budget records the conversation quotes least, within the older half first ([#3657](https://github.com/sokolaidev/maf-extensions/issues/3657)) ([4964331](https://github.com/sokolaidev/maf-extensions/commit/4964331be77c4453bfecbb945c5dad989b7f4923))
* **maf-compaction:** give background record workers their own admission deadline, background_chain_seconds ([#3664](https://github.com/sokolaidev/maf-extensions/issues/3664)) ([898275c](https://github.com/sokolaidev/maf-extensions/commit/898275c2c57a96f056a920dcfc5994643a1c93a9))
* **maf-compaction:** have a worker ask for several summarizer-written records at once ([#3633](https://github.com/sokolaidev/maf-extensions/issues/3633)) ([29dee01](https://github.com/sokolaidev/maf-extensions/commit/29dee01a5b13e280d01e89a32690c96828778b06))
* **maf-compaction:** let over-budget notices and record drops go on to a lower mark ([#3652](https://github.com/sokolaidev/maf-extensions/issues/3652)) ([0b7f3f1](https://github.com/sokolaidev/maf-extensions/commit/0b7f3f130800626db878fd89d811206473dbcba4))
* **maf-compaction:** log how much of the standing records covers superseded reads ([#3626](https://github.com/sokolaidev/maf-extensions/issues/3626)) ([b6bb1ea](https://github.com/sokolaidev/maf-extensions/commit/b6bb1eab67c8046a0054c56f3e2b6008aea693a1))
* **maf-compaction:** report what record work could still save, and optionally skip a chain that cannot fit ([#3654](https://github.com/sokolaidev/maf-extensions/issues/3654)) ([52fd3b9](https://github.com/sokolaidev/maf-extensions/commit/52fd3b97a3ef86135ef2460641e71338eee05265))
* **maf-compaction:** send records dropped over budget again once the prompt has room ([#3627](https://github.com/sokolaidev/maf-extensions/issues/3627)) ([de80958](https://github.com/sokolaidev/maf-extensions/commit/de80958f92b6c7921e20d2048e86f35dcf0ff23d))


### Fixes

* **maf-compaction:** keep background merges across lossless reshapes and skip rewritten records ([#3643](https://github.com/sokolaidev/maf-extensions/issues/3643)) ([2a8bfb6](https://github.com/sokolaidev/maf-extensions/commit/2a8bfb6f2098658a435ec3a7576da1f91f603989))
* **maf-compaction:** keep covered tool results out of rebuilt prompts below the trigger ([#3649](https://github.com/sokolaidev/maf-extensions/issues/3649)) ([199f1d5](https://github.com/sokolaidev/maf-extensions/commit/199f1d5dd9cf997ebac7877c940f98350b06d2d3))
* **maf-compaction:** keep over-budget rewrites off records a background merge holds ([#3623](https://github.com/sokolaidev/maf-extensions/issues/3623)) ([728f8ba](https://github.com/sokolaidev/maf-extensions/commit/728f8bad03aafe8020c92d60f9e5d10a4c40cacf))


### Performance

* **compaction:** reuse settled rounds after an assistant reply and a user message ([#3641](https://github.com/sokolaidev/maf-extensions/issues/3641)) ([74e8a66](https://github.com/sokolaidev/maf-extensions/commit/74e8a661470aeed72eca860bb91c319473ef1784))
* **maf-compaction:** apply a run of prepared record writes with one grouping of the list ([#3656](https://github.com/sokolaidev/maf-extensions/issues/3656)) ([5ec4ccf](https://github.com/sokolaidev/maf-extensions/commit/5ec4ccfbc63d058dcf46dd3f88876cf12863b326))
* **maf-compaction:** do not walk the record edits again in the chain after an entry walk that changed nothing ([#3634](https://github.com/sokolaidev/maf-extensions/issues/3634)) ([218fd5c](https://github.com/sokolaidev/maf-extensions/commit/218fd5c60a6e873e3b043eecfae765bdc75aa9c1))
* **maf-compaction:** reuse settled tool rounds after refetch notices bring a prompt under budget ([#3644](https://github.com/sokolaidev/maf-extensions/issues/3644)) ([f4a5447](https://github.com/sokolaidev/maf-extensions/commit/f4a544795d7489fe837b06a2a0141ba6d6ab3d95))
* **maf-compaction:** send the parts of one merge or rewrite together ([#3653](https://github.com/sokolaidev/maf-extensions/issues/3653)) ([a9cb4a0](https://github.com/sokolaidev/maf-extensions/commit/a9cb4a007957b611af46a5fd89138f81c26eac0d))

## [0.43.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.42.1...maf-compaction-v0.43.0) (2026-12-21)


### Features

* support MAF 1.29 across sandbox tools, compaction and Cachebench ([#3590](https://github.com/sokolaidev/maf-extensions/issues/3590)) ([174e2cb](https://github.com/sokolaidev/maf-extensions/commit/174e2cb18832f9668794974b9194446d2d6969d3))

## [0.42.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.42.0...maf-compaction-v0.42.1) (2026-12-20)


### Fixes

* **maf-compaction:** continue the carried view when the framework reconciled the list before the pass ([#3610](https://github.com/sokolaidev/maf-extensions/issues/3610)) ([9ebb8c2](https://github.com/sokolaidev/maf-extensions/commit/9ebb8c2fba16bffc4771b6dc4d2b862ad12bc371))

## [0.42.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.41.0...maf-compaction-v0.42.0) (2026-12-20)


### Features

* **maf-compaction:** add a records_drop_allowed() host seam for drop_records_over_budget ([#3597](https://github.com/sokolaidev/maf-extensions/issues/3597)) ([fa5ab73](https://github.com/sokolaidev/maf-extensions/commit/fa5ab73098170675a318a9848b5bba722424d114))


### Fixes

* **compaction:** keep a kept view whose summarized-by links changed through a shared annotation ([#3599](https://github.com/sokolaidev/maf-extensions/issues/3599)) ([4c9c12d](https://github.com/sokolaidev/maf-extensions/commit/4c9c12d7e3e69f3013314564991c218118530c10))

## [0.41.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.40.0...maf-compaction-v0.41.0) (2026-12-19)


### Features

* **maf-compaction:** refetch anywhere and drop the oldest records before refusing an over-budget prompt ([#3576](https://github.com/sokolaidev/maf-extensions/issues/3576)) ([2ee8240](https://github.com/sokolaidev/maf-extensions/commit/2ee824071d6949e39b564f60adabac6296c7ceb9))


### Fixes

* **compaction:** name the changed message and field when a kept view is declined ([#3551](https://github.com/sokolaidev/maf-extensions/issues/3551)) ([14badaa](https://github.com/sokolaidev/maf-extensions/commit/14badaa72e4bb09841ee70c4b407de1484d9dd10))
* use POSIX pax tar headers in source distributions ([#3550](https://github.com/sokolaidev/maf-extensions/issues/3550)) ([38961a3](https://github.com/sokolaidev/maf-extensions/commit/38961a31e07445364fb95aad4172d22d480fc9a4))

## [0.40.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.39.0...maf-compaction-v0.40.0) (2026-12-18)


### Features

* **compaction:** check tool records for lost findings and contradictory directions ([#3536](https://github.com/sokolaidev/maf-extensions/issues/3536)) ([46fbb84](https://github.com/sokolaidev/maf-extensions/commit/46fbb84b0e20ee16b0bedeaf62c39a7de5a39356))
* **compaction:** reuse settled rounds of parallel tool calls ([#3538](https://github.com/sokolaidev/maf-extensions/issues/3538)) ([3a5c3da](https://github.com/sokolaidev/maf-extensions/commit/3a5c3daaeadced27ffea4d655923daca1f6fe961))
* **maf-compaction:** count the edits the re-read limit holds ([#3541](https://github.com/sokolaidev/maf-extensions/issues/3541)) ([0e99de1](https://github.com/sokolaidev/maf-extensions/commit/0e99de1a7817d419632995e314067830a9dd0bec))


### Fixes

* **compaction:** keep the prompt cache warm after a closing budget refusal ([#3542](https://github.com/sokolaidev/maf-extensions/issues/3542)) ([3627082](https://github.com/sokolaidev/maf-extensions/commit/3627082642e02e8e9a760029b44bba03b5799ace))
* **compaction:** write records before recall stops where no ask has been answered ([#3540](https://github.com/sokolaidev/maf-extensions/issues/3540)) ([001ea5c](https://github.com/sokolaidev/maf-extensions/commit/001ea5c4e6d35378a4e839267311758e8163846e))

## [0.39.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.38.1...maf-compaction-v0.39.0) (2026-12-18)


### Features

* **compaction:** a prepared record write the pass cannot apply is counted write_discarded and logged ([#3504](https://github.com/sokolaidev/maf-extensions/issues/3504)) ([b393a56](https://github.com/sokolaidev/maf-extensions/commit/b393a56c0306017272c819b29a195a89f88d170b))
* **compaction:** judge source directives separately from writer instructions ([#3530](https://github.com/sokolaidev/maf-extensions/issues/3530)) ([2203243](https://github.com/sokolaidev/maf-extensions/commit/22032436e8608a91cccc1d784ce69fc96885d4ac))
* **compaction:** let a host mark a content item as sent for one call only, so a stored view matches the message with and without it ([#3501](https://github.com/sokolaidev/maf-extensions/issues/3501)) ([9912649](https://github.com/sokolaidev/maf-extensions/commit/9912649cc754e9f2cdc43b8723c24cea5b4c2a2d))


### Fixes

* **compaction:** a handed-over stored-pass worker is given only what the host handed the turn where the run comes back in another form ([#3499](https://github.com/sokolaidev/maf-extensions/issues/3499)) ([e1c69a0](https://github.com/sokolaidev/maf-extensions/commit/e1c69a0f28a638d85836c546844e56c77c3e6aa4))
* **compaction:** keep late record merge answers and skip batches already refused or timed out ([#3510](https://github.com/sokolaidev/maf-extensions/issues/3510)) ([97cff3e](https://github.com/sokolaidev/maf-extensions/commit/97cff3e6c1c9a7b7275c4cb23a13f84ecc110f50))
* **compaction:** keep prose results when a record lists only tool names ([#3511](https://github.com/sokolaidev/maf-extensions/issues/3511)) ([93c3216](https://github.com/sokolaidev/maf-extensions/commit/93c321657e94e7c57332cfa3eef0dab84725ba75))
* **compaction:** keep the shed off tool groups a worker record write is out for ([#3515](https://github.com/sokolaidev/maf-extensions/issues/3515)) ([4ac654b](https://github.com/sokolaidev/maf-extensions/commit/4ac654b05eb8f145b982d90793bc1aff2f29933e))
* **compaction:** reuse settled rounds with refetchable_tools set ([#3507](https://github.com/sokolaidev/maf-extensions/issues/3507)) ([7bedea9](https://github.com/sokolaidev/maf-extensions/commit/7bedea9a25ac30aba5d7389e6758805844660d85))


### Performance

* **compaction:** size summarizer record batches for the output cap and adapt to each session ([#3508](https://github.com/sokolaidev/maf-extensions/issues/3508)) ([ab37bd9](https://github.com/sokolaidev/maf-extensions/commit/ab37bd9a85bc3088b0ce435f95304d733a31e3d8))

## [0.38.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.38.0...maf-compaction-v0.38.1) (2026-12-16)


### Performance

* **compaction:** skip the entry's second walk of accepted reshapes when the walk of every record edit changed nothing ([#3486](https://github.com/sokolaidev/maf-extensions/issues/3486)) ([2f3361c](https://github.com/sokolaidev/maf-extensions/commit/2f3361cdb9147933a8ded23df5b74c4fbf377d22))

## [0.38.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.37.0...maf-compaction-v0.38.0) (2026-12-16)


### Features

* support MAF 1.27 and Foundry 2.0 with per-call history and recall ([#2871](https://github.com/sokolaidev/maf-extensions/issues/2871)) ([23f6944](https://github.com/sokolaidev/maf-extensions/commit/23f69440aca67b2b3f9e10bbf5bb68234826b38f))

## [0.37.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.36.0...maf-compaction-v0.37.0) (2026-12-15)


### Features

* **compaction:** hold repeated-result notices under max_reread_ratio ([#3436](https://github.com/sokolaidev/maf-extensions/issues/3436)) ([42fed03](https://github.com/sokolaidev/maf-extensions/commit/42fed03b2eb87831ae996b163709123c4dc4323c))
* **compaction:** let hosts unload skills already hidden by a record ([#3423](https://github.com/sokolaidev/maf-extensions/issues/3423)) ([2155a9b](https://github.com/sokolaidev/maf-extensions/commit/2155a9b30ad84443206b10c4f77c4e3542de0c57))
* **compaction:** merges_across_reasoning lets background merges reach records before retained reasoning under the budget ([#3437](https://github.com/sokolaidev/maf-extensions/issues/3437)) ([75935a5](https://github.com/sokolaidev/maf-extensions/commit/75935a5cb48607999601231da99b2193a9fccf7b))
* **compaction:** reuse settled tool rounds after a pass the closing budget check refused without editing the list ([#3433](https://github.com/sokolaidev/maf-extensions/issues/3433)) ([e961fb6](https://github.com/sokolaidev/maf-extensions/commit/e961fb65bf98a1f80cc4e72851bf31c92d459632))


### Fixes

* **compaction:** check a put-back record's marks after the pass's result edits are back ([#3432](https://github.com/sokolaidev/maf-extensions/issues/3432)) ([c3eb811](https://github.com/sokolaidev/maf-extensions/commit/c3eb811a95657adbf1c02e7ce239c7016359317c))

## [0.36.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.35.0...maf-compaction-v0.36.0) (2026-12-14)


### Features

* **compaction:** hold prepared record writes while the prompt cache is warm ([#3419](https://github.com/sokolaidev/maf-extensions/issues/3419)) ([0fca10a](https://github.com/sokolaidev/maf-extensions/commit/0fca10a24803103375af32f6a8f9a8016da97fb7))


### Fixes

* **compaction:** list the values to quote for every call in a summarizer record request ([#3418](https://github.com/sokolaidev/maf-extensions/issues/3418)) ([ac51840](https://github.com/sokolaidev/maf-extensions/commit/ac51840b277ac7ea6d7bc6b543c366df466f4680))
* **compaction:** name a record, a recall, a hosted and an informational call apart when settled rounds are not reused ([#3416](https://github.com/sokolaidev/maf-extensions/issues/3416)) ([ebfb1dd](https://github.com/sokolaidev/maf-extensions/commit/ebfb1ddc3fb66b79dd3862f34cf55231aa448f0b))

## [0.35.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.34.0...maf-compaction-v0.35.0) (2026-12-14)


### Features

* **compaction:** name why a round is not one plain tool call when settled rounds are not reused ([#3411](https://github.com/sokolaidev/maf-extensions/issues/3411)) ([3ca1074](https://github.com/sokolaidev/maf-extensions/commit/3ca1074f60474e34a0b71462c5e25d8b5b7ba818))
* **compaction:** say why a summarizer record leaves tool groups uncovered ([#3408](https://github.com/sokolaidev/maf-extensions/issues/3408)) ([f63c48e](https://github.com/sokolaidev/maf-extensions/commit/f63c48e314d9e4a0f7d1709cd307c36dd36cd810))

## [0.34.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.33.0...maf-compaction-v0.34.0) (2026-12-13)


### Features

* **compaction:** let hosts unload skills across model calls and turns ([#3383](https://github.com/sokolaidev/maf-extensions/issues/3383)) ([d698120](https://github.com/sokolaidev/maf-extensions/commit/d69812036798ea5290e10bf7b3f900c8077dbaca))
* **compaction:** say at INFO why a carried view was declined ([#3399](https://github.com/sokolaidev/maf-extensions/issues/3399)) ([9938efa](https://github.com/sokolaidev/maf-extensions/commit/9938efadfde8ab56e2606bec67ba903a7ec75b5b))
* **compaction:** say why a carried view's layout cannot be represented ([#3395](https://github.com/sokolaidev/maf-extensions/issues/3395)) ([768033f](https://github.com/sokolaidev/maf-extensions/commit/768033f9c502b09a3830f999643523117c9bf343))


### Fixes

* **maf-compaction:** a summarizer record marks each call it accounts for ([#3398](https://github.com/sokolaidev/maf-extensions/issues/3398)) ([68f9cfb](https://github.com/sokolaidev/maf-extensions/commit/68f9cfb2eb12663a162f973a68b8b0ee2b907f9a))

## [0.33.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.32.0...maf-compaction-v0.33.0) (2026-12-12)


### Features

* **compaction:** measure field and prose vetoes separately in shadow mode ([#3380](https://github.com/sokolaidev/maf-extensions/issues/3380)) ([be4fc8f](https://github.com/sokolaidev/maf-extensions/commit/be4fc8f624b1dc235cfabc9cf198b32b429a3c78))
* **compaction:** replace older refetchable tool results with call-again notices ([#3382](https://github.com/sokolaidev/maf-extensions/issues/3382)) ([45a031a](https://github.com/sokolaidev/maf-extensions/commit/45a031abec8859aff1435d180efe59194e37eb0a))


### Fixes

* **compaction:** name the part of the pass before that changed the list when a carried pass cannot reuse its settled rounds ([#3385](https://github.com/sokolaidev/maf-extensions/issues/3385)) ([2459459](https://github.com/sokolaidev/maf-extensions/commit/2459459a9018433fc8fd9a8239848698cff3b9af))

## [0.32.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.31.1...maf-compaction-v0.32.0) (2026-12-12)


### Features

* **compaction:** defer ready background record merges while the prompt cache is warm (merge_cache_seconds) ([#3364](https://github.com/sokolaidev/maf-extensions/issues/3364)) ([abbd502](https://github.com/sokolaidev/maf-extensions/commit/abbd502b7b42c0534ea11299353fb515b45af7ac))
* **compaction:** defer_stored_chain hands an over-budget stored pass's summarizer work to a worker that outlives the run ([#3369](https://github.com/sokolaidev/maf-extensions/issues/3369)) ([0e72116](https://github.com/sokolaidev/maf-extensions/commit/0e72116e386a45680cb12335425b07601e52464c))
* **compaction:** hold an under-budget resource edit that costs more cached prompt than it saves ([#3375](https://github.com/sokolaidev/maf-extensions/issues/3375)) ([49bff69](https://github.com/sokolaidev/maf-extensions/commit/49bff693656ff79b267bdaa1d20178e922453f22))


### Fixes

* **compaction:** say on each carried pass whether it reused its settled tool rounds, and why not ([#3372](https://github.com/sokolaidev/maf-extensions/issues/3372)) ([e2462c0](https://github.com/sokolaidev/maf-extensions/commit/e2462c0e81d5647fa803f10e4ff32916cf543a89))
* **maf-compaction:** a cut-off answer to a summarizer record request halves the next request and its groups are asked for again ([#3368](https://github.com/sokolaidev/maf-extensions/issues/3368)) ([f0af69f](https://github.com/sokolaidev/maf-extensions/commit/f0af69f997ba278d4e49a844f2febc4cf523cd35))

## [0.31.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.31.0...maf-compaction-v0.31.1) (2026-12-11)


### Fixes

* **compaction:** let background record writes finish across foreground passes ([#3353](https://github.com/sokolaidev/maf-extensions/issues/3353)) ([e52d06c](https://github.com/sokolaidev/maf-extensions/commit/e52d06c1a0793b75e5ba7351bc27adabe624eb63))

## [0.31.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.30.0...maf-compaction-v0.31.0) (2026-12-10)


### Features

* **compaction:** configure tool-result token retention and reuse tokens across replicas ([#3321](https://github.com/sokolaidev/maf-extensions/issues/3321)) ([37d4555](https://github.com/sokolaidev/maf-extensions/commit/37d45555e3f82dc6dba19b0fd9680eaee84aa509))
* **compaction:** write tool records between calls once recall stops ([#3320](https://github.com/sokolaidev/maf-extensions/issues/3320)) ([0c6694a](https://github.com/sokolaidev/maf-extensions/commit/0c6694a1702efadddd86117ec170c2fd7bba6e1b))


### Fixes

* **compaction:** admit larger tool groups and bound record-writing latency ([#3331](https://github.com/sokolaidev/maf-extensions/issues/3331)) ([afd1a2a](https://github.com/sokolaidev/maf-extensions/commit/afd1a2a84d17ab2ed0877f2ddd6044064487e3d1))
* **compaction:** collapse repeated tool results while preserving each copy's labels ([#3332](https://github.com/sokolaidev/maf-extensions/issues/3332)) ([5972d11](https://github.com/sokolaidev/maf-extensions/commit/5972d11e1a35e575edd02e185cc972329ee6edcc))
* **compaction:** compare records with decoded JSON tool values ([#3330](https://github.com/sokolaidev/maf-extensions/issues/3330)) ([d63e96b](https://github.com/sokolaidev/maf-extensions/commit/d63e96bc68e3a75d341dc6002d8eb6362117d467))
* **compaction:** reuse settled tool rounds when a client retains its raw response ([#3333](https://github.com/sokolaidev/maf-extensions/issues/3333)) ([00d496f](https://github.com/sokolaidev/maf-extensions/commit/00d496fa885897eef1b2ba323d9a5468784ba318))

## [0.30.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.29.0...maf-compaction-v0.30.0) (2026-12-10)


### Features

* **compaction:** have the summarizer write the record once recall has stopped for a session ([#3290](https://github.com/sokolaidev/maf-extensions/issues/3290)) ([4aad43d](https://github.com/sokolaidev/maf-extensions/commit/4aad43dda679ae6dc5e509fbcbe19e3bdcad7989))
* **compaction:** integrate host-owned prompt judging across generation paths ([#3317](https://github.com/sokolaidev/maf-extensions/issues/3317)) ([4e680ca](https://github.com/sokolaidev/maf-extensions/commit/4e680ca54a2b4f2bb3c913a84964a8eae97411b9))
* **compaction:** keep the newest copy of repeated read-only tool results ([#3318](https://github.com/sokolaidev/maf-extensions/issues/3318)) ([700c62a](https://github.com/sokolaidev/maf-extensions/commit/700c62a23506677c450106ff598fc3b235279a7d))
* **compaction:** keep_record_ask sends a record request's trailing ask again before the record, so the next call extends the record request ([#3308](https://github.com/sokolaidev/maf-extensions/issues/3308)) ([f64e5ad](https://github.com/sokolaidev/maf-extensions/commit/f64e5ad020c28fbae072aa7ede9bc4bdb5acbd20))
* **compaction:** reuse judgments only for matching content and host policy ([#3293](https://github.com/sokolaidev/maf-extensions/issues/3293)) ([d2776da](https://github.com/sokolaidev/maf-extensions/commit/d2776da689d6446ab4e4fc2407ce34a69fa1a848))


### Fixes

* **compaction:** keep persisted views writable after an interrupted run ([#3305](https://github.com/sokolaidev/maf-extensions/issues/3305)) ([e1c9938](https://github.com/sokolaidev/maf-extensions/commit/e1c9938efdf200c2178d0c9b08e9f38dac5bcdc9))
* **compaction:** stop recounting, building and keeping staged copies a record-edit replay does not need ([#3313](https://github.com/sokolaidev/maf-extensions/issues/3313)) ([75e1fd0](https://github.com/sokolaidev/maf-extensions/commit/75e1fd05f3c44e6f864952df2ff493d3cc09f99f))


### Performance

* **compaction:** reuse settled summaries and removal notes when storing a long turn ([#3315](https://github.com/sokolaidev/maf-extensions/issues/3315)) ([8f5e0e5](https://github.com/sokolaidev/maf-extensions/commit/8f5e0e5a1318dd4a3c21b5f88659ca5a791a06f4))
* **compaction:** reuse settled tool rounds and replay independent record merges together ([#3307](https://github.com/sokolaidev/maf-extensions/issues/3307)) ([e2b7849](https://github.com/sokolaidev/maf-extensions/commit/e2b7849e47b90682c9d3aeb1cf6962d9b6805c8e))
* **compaction:** reuse the earlier-turn layout digest when saving a continued view ([#3306](https://github.com/sokolaidev/maf-extensions/issues/3306)) ([c6ceb1d](https://github.com/sokolaidev/maf-extensions/commit/c6ceb1d2378cc9c587351df6615473d8a673e3e2))

## [0.29.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.28.0...maf-compaction-v0.29.0) (2026-12-09)


### Features

* **compaction:** configure host-owned judgment policies and report model identity ([#3277](https://github.com/sokolaidev/maf-extensions/issues/3277)) ([5bc4d00](https://github.com/sokolaidev/maf-extensions/commit/5bc4d0087a33b9d8cb79f316da56efaa58ea8f32))
* **compaction:** recognize a surviving user field when measuring record omissions ([#3273](https://github.com/sokolaidev/maf-extensions/issues/3273)) ([734459e](https://github.com/sokolaidev/maf-extensions/commit/734459ef687cfdc09d4e2a934efa9ab27b5febcd))


### Performance

* **compaction:** reuse unchanged tool-result tokens across compaction passes ([#3275](https://github.com/sokolaidev/maf-extensions/issues/3275)) ([5fcb356](https://github.com/sokolaidev/maf-extensions/commit/5fcb356a409a661e3f0e2321889c3e865e0c2fc7))

## [0.28.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.27.2...maf-compaction-v0.28.0) (2026-12-08)


### Features

* **compaction:** log how many seconds each stage of a pass took, and what the view store cost each turn ([#3269](https://github.com/sokolaidev/maf-extensions/issues/3269)) ([4ca7b64](https://github.com/sokolaidev/maf-extensions/commit/4ca7b640db784c4000dd9049a81a35496c3cabed))


### Fixes

* **compaction:** read the message list once per record-edit replay state, not once per stored edit ([#3260](https://github.com/sokolaidev/maf-extensions/issues/3260)) ([cd1ee41](https://github.com/sokolaidev/maf-extensions/commit/cd1ee41cc7dd2bb3efb45ec71afe35c17ef2e6b7))
* **compaction:** store a kept record and a refused rewrite by the digest of its transcript ([#3267](https://github.com/sokolaidev/maf-extensions/issues/3267)) ([aad967c](https://github.com/sokolaidev/maf-extensions/commit/aad967c2795c50f87c08f3f16bebabce480bdd26))
* **compaction:** store a refused merge by digest and each record-edit text once ([#3261](https://github.com/sokolaidev/maf-extensions/issues/3261)) ([2604aa8](https://github.com/sokolaidev/maf-extensions/commit/2604aa890630daa326040c6e5775280e3889450a))


### Performance

* **compaction:** check the texts of a journal once when kept records are restored ([#3271](https://github.com/sokolaidev/maf-extensions/issues/3271)) ([7b82704](https://github.com/sokolaidev/maf-extensions/commit/7b8270453a058b69b81710d9b1950141071c029a))

## [0.27.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.27.1...maf-compaction-v0.27.2) (2026-12-07)


### Fixes

* **compaction:** cut a resumed turn's persisted view at the turn's user message ([#3243](https://github.com/sokolaidev/maf-extensions/issues/3243)) ([2bbbaa0](https://github.com/sokolaidev/maf-extensions/commit/2bbbaa08125d5788ea2ec655c7882f77318969e7))
* prevent superseded write placeholders and report corrupted files ([#3245](https://github.com/sokolaidev/maf-extensions/issues/3245)) ([a021408](https://github.com/sokolaidev/maf-extensions/commit/a021408b0d4ffa7eea4816d5b5899210711fcf6c))

## [0.27.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.27.0...maf-compaction-v0.27.1) (2026-12-06)


### Documentation

* **compaction:** guide readers from trimming a tool result to restoring a session ([#3209](https://github.com/sokolaidev/maf-extensions/issues/3209)) ([43503e6](https://github.com/sokolaidev/maf-extensions/commit/43503e6a10a4197cdc667b92ada731b514959690))

## [0.27.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.26.1...maf-compaction-v0.27.0) (2026-12-06)


### Features

* **compaction:** split oversized record merges and rewrites across answers ([#3189](https://github.com/sokolaidev/maf-extensions/issues/3189)) ([8fd944d](https://github.com/sokolaidev/maf-extensions/commit/8fd944dc2073de0f0f730d8db0e3695a577d0d07))
* shorten stale tool results using the resources a search or batch edit reports ([#3202](https://github.com/sokolaidev/maf-extensions/issues/3202)) ([f02ae2c](https://github.com/sokolaidev/maf-extensions/commit/f02ae2c27646aba86011072b1d9c83e0efb82da8))


### Fixes

* **compaction:** discard stale stored views after a mid-turn rebuild ([#3203](https://github.com/sokolaidev/maf-extensions/issues/3203)) ([3c8c081](https://github.com/sokolaidev/maf-extensions/commit/3c8c081bc11bb78c5e3fdf5bf100f02cbdaa15cd))

## [0.26.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.26.0...maf-compaction-v0.26.1) (2026-12-05)


### Fixes

* **compaction:** direct models to working memory for their own notes ([#3169](https://github.com/sokolaidev/maf-extensions/issues/3169)) ([7186dea](https://github.com/sokolaidev/maf-extensions/commit/7186dea243356b3f80d97780c5b87be3bba44653))
* **compaction:** identify the judge candidate shared by duplicate record-role observations ([#3171](https://github.com/sokolaidev/maf-extensions/issues/3171)) ([478dcd9](https://github.com/sokolaidev/maf-extensions/commit/478dcd91f354e969de25c386a798d8e3d01cdc02))
* **compaction:** join shed notes in the order their groups stand in the list ([#3192](https://github.com/sokolaidev/maf-extensions/issues/3192)) ([a13fbd1](https://github.com/sokolaidev/maf-extensions/commit/a13fbd17d80f97b30ee51918b559a7c9ccfa7933))
* keep MAF 1.25 logging compatible on fresh installs ([#3174](https://github.com/sokolaidev/maf-extensions/issues/3174)) ([88fa052](https://github.com/sokolaidev/maf-extensions/commit/88fa0528b30a169bb03a6c12db295e0309112f3e))

## [0.26.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.25.0...maf-compaction-v0.26.0) (2026-12-04)


### Features

* **compaction:** let a host reject a forced record call and have it asked for again ([#3161](https://github.com/sokolaidev/maf-extensions/issues/3161)) ([73cc539](https://github.com/sokolaidev/maf-extensions/commit/73cc5396ce084545318670d4720c61a2af887e3c))


### Fixes

* **compaction:** restore the persisted view when a host hands back a result the superseded-resource stage shortened ([#3164](https://github.com/sokolaidev/maf-extensions/issues/3164)) ([8d24b96](https://github.com/sokolaidev/maf-extensions/commit/8d24b961471d03880645730e0fc0fbc97c8aba78))

## [0.25.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.24.0...maf-compaction-v0.25.0) (2026-12-03)


### ⚠ BREAKING CHANGES

* **compaction:** remove saved_view_key; the persisted view replaces it ([#3144](https://github.com/sokolaidev/maf-extensions/issues/3144))

### Features

* **compaction:** remove saved_view_key; the persisted view replaces it ([#3144](https://github.com/sokolaidev/maf-extensions/issues/3144)) ([5fc289a](https://github.com/sokolaidev/maf-extensions/commit/5fc289ad5d82f045eb7ba89912ca2b5823dc163e))


### Fixes

* **compaction:** keep the persisted view after the superseded-resource stage shortens a message ([#3152](https://github.com/sokolaidev/maf-extensions/issues/3152)) ([dde81d9](https://github.com/sokolaidev/maf-extensions/commit/dde81d9fb8d1f21893cc614c2b0955ea8e090208))

## [0.24.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.23.1...maf-compaction-v0.24.0) (2026-12-03)


### Features

* **compaction:** let the stored-history pass cut its view at what the host handed the turn ([#3127](https://github.com/sokolaidev/maf-extensions/issues/3127)) ([6a862a6](https://github.com/sokolaidev/maf-extensions/commit/6a862a6a5168b6664f6b20027a7929fe33c94af8))
* **compaction:** measure record role preservation with bounded decision requests ([#2824](https://github.com/sokolaidev/maf-extensions/issues/2824)) ([9009856](https://github.com/sokolaidev/maf-extensions/commit/90098568a91606e097447c7f996e3f7fc2df62fd))
* **compaction:** never form a record merge batch across the turn boundary ([#3109](https://github.com/sokolaidev/maf-extensions/issues/3109)) ([2fe73b2](https://github.com/sokolaidev/maf-extensions/commit/2fe73b2b3148bb2c86648852d10880ce5bf2099f))
* **compaction:** shorten superseded resource reads and write arguments, driven by host-supplied tool specs ([#3037](https://github.com/sokolaidev/maf-extensions/issues/3037)) ([99d9472](https://github.com/sokolaidev/maf-extensions/commit/99d9472ca035b246754f2ee5e80929f7a4ddc95b))


### Fixes

* **compaction:** keep a sound carried view when a new message was numbered with a positional id the view holds ([#3121](https://github.com/sokolaidev/maf-extensions/issues/3121)) ([f59917a](https://github.com/sokolaidev/maf-extensions/commit/f59917aaf14cf301abe7e0ae4d6976c08dfc9e8d))
* **compaction:** write the persisted view when a pass rewrites the run's own records ([#3120](https://github.com/sokolaidev/maf-extensions/issues/3120)) ([3d47be5](https://github.com/sokolaidev/maf-extensions/commit/3d47be528af498591a3898d6b615ee4b873389d2))

## [0.23.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.23.0...maf-compaction-v0.23.1) (2026-12-02)


### Fixes

* **compaction:** match a remembered lossy answer and a completed background sweep by the records' lineage ([#3103](https://github.com/sokolaidev/maf-extensions/issues/3103)) ([7a7f8a1](https://github.com/sokolaidev/maf-extensions/commit/7a7f8a1edde14f11db0392a6e9cb08157430f13e))
* **compaction:** store each record edit's shed state as what changed since the edit before, so session state grows with sheds rather than edits times sheds ([#3104](https://github.com/sokolaidev/maf-extensions/issues/3104)) ([1d964a7](https://github.com/sokolaidev/maf-extensions/commit/1d964a7fca4492fc9f482dc8c258076a6cc65c4a))

## [0.23.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.7...maf-compaction-v0.23.0) (2026-12-01)


### Features

* **compaction:** let a newer preserved copy of a host's state supersede the older ones for a pass ([#3093](https://github.com/sokolaidev/maf-extensions/issues/3093)) ([ff6fae8](https://github.com/sokolaidev/maf-extensions/commit/ff6fae883113ea2046a935d52c5fbc39074a5b35))
* **compaction:** ship file and Azure Blob stores for the persisted view ([#3081](https://github.com/sokolaidev/maf-extensions/issues/3081)) ([4984619](https://github.com/sokolaidev/maf-extensions/commit/49846198db335e2bf9c4e79879de04250158a6a3))


### Fixes

* **compaction:** ask for a record when unrecorded tool groups push a prompt over its sending budget ([#3097](https://github.com/sokolaidev/maf-extensions/issues/3097)) ([d2fb15f](https://github.com/sokolaidev/maf-extensions/commit/d2fb15fe3328199548cad7b3c96900235ac0ec76))
* **compaction:** rebuild invalidated views before reuse and log the reason ([#3099](https://github.com/sokolaidev/maf-extensions/issues/3099)) ([55ba1b5](https://github.com/sokolaidev/maf-extensions/commit/55ba1b5167d2d387d6464e6265037ba61c2f6abb))
* **compaction:** say which input a refused persisted view was bound to, and log each turn's view outcomes ([#3095](https://github.com/sokolaidev/maf-extensions/issues/3095)) ([04e0b02](https://github.com/sokolaidev/maf-extensions/commit/04e0b0283375948f75dc495b2bcad656b55a21cb))

## [0.22.7](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.6...maf-compaction-v0.22.7) (2026-11-30)


### Fixes

* **compaction:** check a kept view's notes against the list the call sends, so records a pass inserted do not decline it ([#3085](https://github.com/sokolaidev/maf-extensions/issues/3085)) ([bf3490e](https://github.com/sokolaidev/maf-extensions/commit/bf3490eaf7448d3d97f7b7e6af7f15acfb456fb2))
* **compaction:** judge a record answer cut off at the output limit by its value coverage instead of refusing it whole ([#3087](https://github.com/sokolaidev/maf-extensions/issues/3087)) ([2a416e4](https://github.com/sokolaidev/maf-extensions/commit/2a416e4d555e268b36caa4222ceaaaaffc91b680))
* **compaction:** name the session whose carried view the evicted and over-cap release lines let go ([#3090](https://github.com/sokolaidev/maf-extensions/issues/3090)) ([ae9559d](https://github.com/sokolaidev/maf-extensions/commit/ae9559d8dcbe1ed62a6097368223f30252e9c59e))

## [0.22.6](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.5...maf-compaction-v0.22.6) (2026-11-30)


### Fixes

* **compaction:** log why a carried view is released outside the pass that declines it ([#3083](https://github.com/sokolaidev/maf-extensions/issues/3083)) ([6fc223b](https://github.com/sokolaidev/maf-extensions/commit/6fc223b0993ca44616fb131091aa1a920e675c41))
* **compaction:** log why a matched carried or saved view does not fit the history a call was handed ([#3082](https://github.com/sokolaidev/maf-extensions/issues/3082)) ([98d242f](https://github.com/sokolaidev/maf-extensions/commit/98d242f0f91a2df6fab8d6bb9a1d3f8cccb0e277))

## [0.22.5](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.4...maf-compaction-v0.22.5) (2026-11-30)


### Fixes

* **compaction:** read a model reply that repeats a note or a record after a persisted view as new history, not a stored copy ([#3079](https://github.com/sokolaidev/maf-extensions/issues/3079)) ([0076c72](https://github.com/sokolaidev/maf-extensions/commit/0076c72bcdeb580b3b17535c5d30e901d2fbf1e6))

## [0.22.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.3...maf-compaction-v0.22.4) (2026-11-30)


### Fixes

* **compaction:** rewrite the persisted view after a stored-history pass only when its bound decisions changed, and only over a view this process wrote or restored ([#3076](https://github.com/sokolaidev/maf-extensions/issues/3076)) ([ebd9621](https://github.com/sokolaidev/maf-extensions/commit/ebd96210df93e510c1576f2b6bddfcc2c709d1fd))

## [0.22.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.2...maf-compaction-v0.22.3) (2026-11-30)


### Fixes

* **compaction:** restore the persisted view after a stored-history pass moves its decisions, and stop a handed_form deadlock ([#3071](https://github.com/sokolaidev/maf-extensions/issues/3071)) ([7e6ffe4](https://github.com/sokolaidev/maf-extensions/commit/7e6ffe4d8c45f5073a5b823ef26fde9d99c1d991))

## [0.22.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.1...maf-compaction-v0.22.2) (2026-11-29)


### Fixes

* **compaction:** apply a ready background merge by its records' own lineage, not a key later history moves ([#3066](https://github.com/sokolaidev/maf-extensions/issues/3066)) ([0bd90b6](https://github.com/sokolaidev/maf-extensions/commit/0bd90b6bc432ec15200f438ca7daf1874a2b87a9))
* **compaction:** restore persisted views after background record searches ([#3064](https://github.com/sokolaidev/maf-extensions/issues/3064)) ([412f791](https://github.com/sokolaidev/maf-extensions/commit/412f7910671c999f375227f153e774b148c59851))

## [0.22.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.22.0...maf-compaction-v0.22.1) (2026-11-29)


### Fixes

* **compaction:** resume persisted views after user folds and history rebuilds ([#3059](https://github.com/sokolaidev/maf-extensions/issues/3059)) ([a087a1b](https://github.com/sokolaidev/maf-extensions/commit/a087a1bff595a2d9e85a9783d6154a60bfde0445))

## [0.22.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.21.0...maf-compaction-v0.22.0) (2026-11-29)


### Features

* **compaction:** match a persisted view on the form the host was handed its messages in ([#3050](https://github.com/sokolaidev/maf-extensions/issues/3050)) ([283d725](https://github.com/sokolaidev/maf-extensions/commit/283d72529039a410739990f7629bd2bb52d08cb9))

## [0.21.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.20.1...maf-compaction-v0.21.0) (2026-11-29)


### Features

* **compaction:** log why a saved or persisted view was declined ([#3030](https://github.com/sokolaidev/maf-extensions/issues/3030)) ([3851363](https://github.com/sokolaidev/maf-extensions/commit/38513635d26370347d3a9efb606dec03cd635154))

## [0.20.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.20.0...maf-compaction-v0.20.1) (2026-11-28)


### Fixes

* **compaction:** persist only what the host handed the turn, and keep request bookkeeping out of the view's binding ([#3028](https://github.com/sokolaidev/maf-extensions/issues/3028)) ([bc39d09](https://github.com/sokolaidev/maf-extensions/commit/bc39d0909188b9f47ead9e9afcada265b862e28c))

## [0.20.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.19.5...maf-compaction-v0.20.0) (2026-11-27)


### Features

* **compaction:** log each pass's mode and merge events, and each worker's events, at INFO ([#3007](https://github.com/sokolaidev/maf-extensions/issues/3007)) ([38dcbc7](https://github.com/sokolaidev/maf-extensions/commit/38dcbc7f373c1352cd714c5ab39a3a1e8692cd76))
* **compaction:** persist the view after every pass and resume another process from it ([#3013](https://github.com/sokolaidev/maf-extensions/issues/3013)) ([228b749](https://github.com/sokolaidev/maf-extensions/commit/228b7491d97fdac6ffe6abeafc4a6b3d4b2451ce))
* **compaction:** the persisted view's two parts and a fenced view store protocol ([#3008](https://github.com/sokolaidev/maf-extensions/issues/3008)) ([51e8107](https://github.com/sokolaidev/maf-extensions/commit/51e81079af399d3b94b0d09d08a6ac9db2cd6003))

## [0.19.5](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.19.4...maf-compaction-v0.19.5) (2026-11-26)


### Fixes

* **compaction:** read past the user phase in a background snapshot's gaps ([#2986](https://github.com/sokolaidev/maf-extensions/issues/2986)) ([080eae0](https://github.com/sokolaidev/maf-extensions/commit/080eae0ce3fe092dc0dde80c0a3e8244d1a91e0d))

## [0.19.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.19.3...maf-compaction-v0.19.4) (2026-11-25)


### Fixes

* **compaction:** combine adjacent removal notes while keeping their source links ([#2971](https://github.com/sokolaidev/maf-extensions/issues/2971)) ([8cafffa](https://github.com/sokolaidev/maf-extensions/commit/8cafffab9bf6c3496a2870f8f7040d6f1653baca))
* **compaction:** leave a shed's notes out of a batch's source key and a snapshot's gaps ([#2973](https://github.com/sokolaidev/maf-extensions/issues/2973)) ([d644e5d](https://github.com/sokolaidev/maf-extensions/commit/d644e5d8ac572e9738b10270e1003328869d131c))
* **compaction:** reuse background merge answers that finish during a foreground pass ([#2975](https://github.com/sokolaidev/maf-extensions/issues/2975)) ([8838ee3](https://github.com/sokolaidev/maf-extensions/commit/8838ee3ae21f0ce8a3ea0880e0627f661748b532))

## [0.19.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.19.2...maf-compaction-v0.19.3) (2026-11-25)


### Fixes

* **compaction:** apply a background merge with the records its snapshot saw eligible ([#2969](https://github.com/sokolaidev/maf-extensions/issues/2969)) ([857a4af](https://github.com/sokolaidev/maf-extensions/commit/857a4af57e2b9bd1f2d8035b36c637338f37883b))

## [0.19.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.19.1...maf-compaction-v0.19.2) (2026-11-24)


### Fixes

* **compaction:** do not ask a record merge whose required values cannot fit the answer budget ([#2961](https://github.com/sokolaidev/maf-extensions/issues/2961)) ([38639b4](https://github.com/sokolaidev/maf-extensions/commit/38639b4f35764c692dbae01c2e18f516792513c8))
* **compaction:** do not send a pending record ask while the prompt its pass leaves fills the sending budget ([#2960](https://github.com/sokolaidev/maf-extensions/issues/2960)) ([af89fef](https://github.com/sokolaidev/maf-extensions/commit/af89feff699e0dd9472fe8b323c09567b5a49db0))
* **compaction:** keep a batch's identity when the next pass covers or sheds the tool rounds between its records ([#2957](https://github.com/sokolaidev/maf-extensions/issues/2957)) ([c48ce5c](https://github.com/sokolaidev/maf-extensions/commit/c48ce5c2267b03db1dd3990fcdb85a3540b01d20))

## [0.19.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.19.0...maf-compaction-v0.19.1) (2026-11-24)


### Fixes

* **compaction:** cap record rewrites and skip targets too short to retain required values ([#2938](https://github.com/sokolaidev/maf-extensions/issues/2938)) ([0279f62](https://github.com/sokolaidev/maf-extensions/commit/0279f62dee2445a301eee9df679ac749e384b010))
* **compaction:** keep a ready background merge answer for the end-of-run pass, and log discarded background work ([#2945](https://github.com/sokolaidev/maf-extensions/issues/2945)) ([1b666b0](https://github.com/sokolaidev/maf-extensions/commit/1b666b0bcf316e32f51f1643f86b58934d071e1b))
* **compaction:** pause recall when the input budget is full and keep retry tool schemas stable ([#2947](https://github.com/sokolaidev/maf-extensions/issues/2947)) ([4ad112f](https://github.com/sokolaidev/maf-extensions/commit/4ad112fa96422279347cd22e25c203848f8a0ee1))
* **compaction:** preserve the agent run context for background record merges ([#2951](https://github.com/sokolaidev/maf-extensions/issues/2951)) ([81eb03f](https://github.com/sokolaidev/maf-extensions/commit/81eb03fe6e6bad1de28a909b9966a70f35d9f406))
* reuse late record merges across runs and account for them in cachebench ([#2949](https://github.com/sokolaidev/maf-extensions/issues/2949)) ([71c4984](https://github.com/sokolaidev/maf-extensions/commit/71c4984a9a631924a82e04f91dca473d2125ab41))

## [0.19.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.18.0...maf-compaction-v0.19.0) (2026-11-23)


### Features

* **compaction:** tell the summarizer the output cap a record merge or rewrite request is sent with ([#2930](https://github.com/sokolaidev/maf-extensions/issues/2930)) ([7e984ed](https://github.com/sokolaidev/maf-extensions/commit/7e984ed03ac84b88d6041f2a432fad183cd2657b))


### Fixes

* **compaction:** keep echoed shed notes and records out of future model requests ([#2928](https://github.com/sokolaidev/maf-extensions/issues/2928)) ([b13562e](https://github.com/sokolaidev/maf-extensions/commit/b13562ed5fea8381547d01ed8aaaa7580be923cf))
* **compaction:** start a turn from its saved layout when the host hands messages back without the links a pass wrote ([#2926](https://github.com/sokolaidev/maf-extensions/issues/2926)) ([9a3ada5](https://github.com/sokolaidev/maf-extensions/commit/9a3ada55defb4bb2b251e38bb7640886377948bf))

## [0.18.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.17.0...maf-compaction-v0.18.0) (2026-11-23)


### Features

* **compaction:** cap how many records one merge batch may hold (record_merge_max_records) ([#2914](https://github.com/sokolaidev/maf-extensions/issues/2914)) ([2a97b4e](https://github.com/sokolaidev/maf-extensions/commit/2a97b4e91a02f78a1d15db7c1abd659363c245fe))


### Fixes

* **compaction:** recognise a forced record whose call was streamed in fragments, so one is not forced after every tool step ([#2915](https://github.com/sokolaidev/maf-extensions/issues/2915)) ([733acfd](https://github.com/sokolaidev/maf-extensions/commit/733acfd10f94a905c063e45047aa7bece9dd3c10))

## [0.17.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.16.0...maf-compaction-v0.17.0) (2026-11-23)


### Features

* **compaction:** resume the first model call from a saved turn view ([#2898](https://github.com/sokolaidev/maf-extensions/issues/2898)) ([7fcbcf5](https://github.com/sokolaidev/maf-extensions/commit/7fcbcf5b85958e3abdb6fe5fbc092a3ac020e444))


### Performance

* **compaction:** reuse settled record decisions between tool calls ([#2897](https://github.com/sokolaidev/maf-extensions/issues/2897)) ([43a0f4c](https://github.com/sokolaidev/maf-extensions/commit/43a0f4c2ac3df76bfe401a70459bdb42e6e06e79))

## [0.16.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.15.1...maf-compaction-v0.16.0) (2026-11-22)


### Features

* adopt MAF 1.25 with qualified streaming and tool contracts ([#2643](https://github.com/sokolaidev/maf-extensions/issues/2643)) ([b045143](https://github.com/sokolaidev/maf-extensions/commit/b04514386cd8d5f036199fb0c6d4a498888a709b))
* **compaction:** count whole messages separately from raw text ([#2885](https://github.com/sokolaidev/maf-extensions/issues/2885)) ([56a02a2](https://github.com/sokolaidev/maf-extensions/commit/56a02a2981bdee072dabd7ee71bb05fd44fabcc4))
* **compaction:** let hosts release a session's cached stack after a turn ([#2890](https://github.com/sokolaidev/maf-extensions/issues/2890)) ([74fc6fd](https://github.com/sokolaidev/maf-extensions/commit/74fc6fd2b44d0cd55c8c04ae10110591f120cc9c))


### Fixes

* **compaction:** move the batch search on past records that cannot pair, give merge requests their own input limit, and merge same-tool records first ([#2868](https://github.com/sokolaidev/maf-extensions/issues/2868)) ([f362ca4](https://github.com/sokolaidev/maf-extensions/commit/f362ca4f286847fedb5b01d16e325387f1cedbf7))


### Performance

* **compaction:** reduce memory use during background record merges ([#2869](https://github.com/sokolaidev/maf-extensions/issues/2869)) ([2bd1bec](https://github.com/sokolaidev/maf-extensions/commit/2bd1bec90a0391975586809b0e80773f5c0debc3))

## [0.15.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.15.0...maf-compaction-v0.15.1) (2026-11-20)


### Fixes

* **compaction:** run a background record-merge worker's steps, and its session's, off the event loop ([#2835](https://github.com/sokolaidev/maf-extensions/issues/2835)) ([02ed885](https://github.com/sokolaidev/maf-extensions/commit/02ed885ed8c510cfd8f9fed9a3008937f40c2e67))

## [0.15.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.14.0...maf-compaction-v0.15.0) (2026-11-19)


### Features

* **compaction:** add opt-in stepped coverage for record merges ([#2794](https://github.com/sokolaidev/maf-extensions/issues/2794)) ([60ff363](https://github.com/sokolaidev/maf-extensions/commit/60ff363ab6b8ef9a0a77dc2a19e6a102298ab8fa))
* **compaction:** add opt-in stepped coverage for record merges ([#2797](https://github.com/sokolaidev/maf-extensions/issues/2797)) ([2ec5ee5](https://github.com/sokolaidev/maf-extensions/commit/2ec5ee50500ee25567d71d465694513e39346b7b))
* **compaction:** merge Responses recall records and qualify them in Cachebench ([#2799](https://github.com/sokolaidev/maf-extensions/issues/2799)) ([9af61a9](https://github.com/sokolaidev/maf-extensions/commit/9af61a9818e2d5844bb9487d62b0ec99507d069c))


### Fixes

* **compaction:** hand the background worker an over-budget pass's history, and keep foreground merges when no worker can start ([#2798](https://github.com/sokolaidev/maf-extensions/issues/2798)) ([1beef46](https://github.com/sokolaidev/maf-extensions/commit/1beef46c4b30afa1ee0a933831c42bd7c66085e3))
* **compaction:** release session references when a phase ends ([#2810](https://github.com/sokolaidev/maf-extensions/issues/2810)) ([f00b232](https://github.com/sokolaidev/maf-extensions/commit/f00b2321a084e45035cc10d488e9dd47c0f7027a))


### Performance

* **compaction:** run a pass's synchronous steps on worker threads so the host's event loop stays free ([#2806](https://github.com/sokolaidev/maf-extensions/issues/2806)) ([728321d](https://github.com/sokolaidev/maf-extensions/commit/728321dd4295f34124ca204037370bf5e16b8fb0))


### Reverts

* **compaction:** remove prematurely merged stepped coverage ([#2796](https://github.com/sokolaidev/maf-extensions/issues/2796)) ([9391cb4](https://github.com/sokolaidev/maf-extensions/commit/9391cb4c63ca7adff8c5f99254855c0de11c54f2))

## [0.14.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.8...maf-compaction-v0.14.0) (2026-11-17)


### Features

* **compaction:** share summary capacity and merge record batches in parallel ([#2788](https://github.com/sokolaidev/maf-extensions/issues/2788)) ([3266d82](https://github.com/sokolaidev/maf-extensions/commit/3266d82147dce8f3d71940cc68c54e9a0e8029d0))


### Fixes

* **compaction:** add opt-in hardened prompts and retry changed policies ([#2778](https://github.com/sokolaidev/maf-extensions/issues/2778)) ([e268236](https://github.com/sokolaidev/maf-extensions/commit/e2682366c503351166a935786c472a37cbf824f7))

## [0.13.8](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.7...maf-compaction-v0.13.8) (2026-11-16)


### Performance

* **maf-compaction:** put saved record edits back with the whole-history work done once per replay, not once per edit, about three times cheaper on the first pass of a run ([#2772](https://github.com/sokolaidev/maf-extensions/issues/2772)) ([ea61aad](https://github.com/sokolaidev/maf-extensions/commit/ea61aadb6d67a3572e3a654481a377bc559ba196))

## [0.13.7](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.6...maf-compaction-v0.13.7) (2026-11-16)


### Performance

* **compaction:** reduce long-history shedding cost by batching removal notes ([#2766](https://github.com/sokolaidev/maf-extensions/issues/2766)) ([5e50da8](https://github.com/sokolaidev/maf-extensions/commit/5e50da885cbe367e85188f4ef89f0a55589105ed))

## [0.13.6](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.5...maf-compaction-v0.13.6) (2026-11-15)


### Fixes

* **maf-compaction:** refuse a harder rewrite that removes under a tenth of its records, so a prompt that stays over the budget no longer asks for both attempts on every pass ([#2762](https://github.com/sokolaidev/maf-extensions/issues/2762)) ([8e7b1f4](https://github.com/sokolaidev/maf-extensions/commit/8e7b1f4bf5922f3d89bef0a6784adc505c56b46d))

## [0.13.5](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.4...maf-compaction-v0.13.5) (2026-11-15)


### Fixes

* **compaction:** resume a per-call pass from the list the previous call's pass left ([#2745](https://github.com/sokolaidev/maf-extensions/issues/2745)) ([2015d20](https://github.com/sokolaidev/maf-extensions/commit/2015d20289836cab669213513742afa343864fca))

## [0.13.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.3...maf-compaction-v0.13.4) (2026-11-14)


### Performance

* **compaction:** avoid rebuilding applied record edits on every pass ([#2735](https://github.com/sokolaidev/maf-extensions/issues/2735)) ([bf38bb8](https://github.com/sokolaidev/maf-extensions/commit/bf38bb8b6d360140ffaf405171cd70c823319a1a))

## [0.13.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.2...maf-compaction-v0.13.3) (2026-11-14)


### Fixes

* **compaction:** cut the per-call pass cost on long conversations: count once per shed, replay at three points, share fingerprints within a replay ([#2733](https://github.com/sokolaidev/maf-extensions/issues/2733)) ([f19d01c](https://github.com/sokolaidev/maf-extensions/commit/f19d01c4f5fc184e63b66d3167c4830cdbc6c561))

## [0.13.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.1...maf-compaction-v0.13.2) (2026-11-14)


### Miscellaneous

* **compaction:** record the unpublished 0.13.1 release ([#2714](https://github.com/sokolaidev/maf-extensions/issues/2714)) ([e19029d](https://github.com/sokolaidev/maf-extensions/commit/e19029d6105d2ec314c107c94c2d510825195182))

## [0.13.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.13.0...maf-compaction-v0.13.1) (2026-11-14)

> **Publication correction.** This version has an immutable GitHub Release and tag but did not reach PyPI. [The publication attempt](https://github.com/sokolaidev/maf-extensions/actions/runs/43542108083/job/132288463816) stopped at the whole-set check: the tag's tree holds sandbox dependents whose `maf-sandbox` ranges no longer overlap, left by #2683 and repaired by #2713, and the publish job builds the siblings from the tag, so this tag cannot pass. The replacement is planned as 0.13.2 through release-please, with the same changes; this note does not establish that the replacement has published.


### Fixes

* **compaction:** let the over-budget chain merge records that precede retained reasoning, so a run's later model calls compact again ([#2707](https://github.com/sokolaidev/maf-extensions/issues/2707)) ([2fcabfc](https://github.com/sokolaidev/maf-extensions/commit/2fcabfcce9ef7aa0dd3d58582843f801456d520a))

## [0.13.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.12.4...maf-compaction-v0.13.0) (2026-11-13)


### Features

* **compaction:** merge records during tools and retain late responses ([#2682](https://github.com/sokolaidev/maf-extensions/issues/2682)) ([f14487f](https://github.com/sokolaidev/maf-extensions/commit/f14487f9186a7a95e8131596c83f297002f49485))


### Fixes

* **compaction:** compact completed recall groups with their reasoning ([#2652](https://github.com/sokolaidev/maf-extensions/issues/2652)) ([69ed24e](https://github.com/sokolaidev/maf-extensions/commit/69ed24ea27be64cef041d5b7f644680e3db336ea))

## [0.12.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.12.3...maf-compaction-v0.12.4) (2026-11-11)


### Fixes

* **compaction:** bound record reduction and retry smaller merge batches ([#2651](https://github.com/sokolaidev/maf-extensions/issues/2651)) ([518b1fa](https://github.com/sokolaidev/maf-extensions/commit/518b1facecefa81ed0eea0e68237b2f32cfec29f))

## [0.12.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.12.2...maf-compaction-v0.12.3) (2026-11-10)


### Fixes

* **compaction:** keep user summaries, folds and removal notes on every later model call of a run ([#2648](https://github.com/sokolaidev/maf-extensions/issues/2648)) ([c117a2a](https://github.com/sokolaidev/maf-extensions/commit/c117a2a840c5a5bbc1a3bbb4880529288514db37))

## [0.12.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.12.1...maf-compaction-v0.12.2) (2026-11-10)


### Fixes

* **compaction:** retain replaced records across model calls ([#2634](https://github.com/sokolaidev/maf-extensions/issues/2634)) ([12e99b7](https://github.com/sokolaidev/maf-extensions/commit/12e99b7938885ecbbc249594b2f27fdcb6b339a0))

## [0.12.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.12.0...maf-compaction-v0.12.1) (2026-11-10)


### Fixes

* **compaction:** preserve recall pairs and metadata during compaction ([#2617](https://github.com/sokolaidev/maf-extensions/issues/2617)) ([8154f13](https://github.com/sokolaidev/maf-extensions/commit/8154f13f2272973259594c347edd115acaf50560))

## [0.12.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.11.1...maf-compaction-v0.12.0) (2026-11-09)


### Features

* **compaction:** pay each model-written record once and keep records within a share of the sending budget ([#2590](https://github.com/sokolaidev/maf-extensions/issues/2590)) ([280f732](https://github.com/sokolaidev/maf-extensions/commit/280f73217c2c19a869f17335885ba718bbcac870))

## [0.11.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.11.0...maf-compaction-v0.11.1) (2026-11-07)


### Fixes

* **compaction:** bound overflow loss and replay shedding across rebuilt runs ([#2525](https://github.com/sokolaidev/maf-extensions/issues/2525)) ([57b4f70](https://github.com/sokolaidev/maf-extensions/commit/57b4f703fccd5d24178330ca7b9a2d81b4fbeb96))

## [0.11.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.10.1...maf-compaction-v0.11.0) (2026-11-04)


### Features

* **maf-compaction:** describes_media, a per-part selector beside describe_media ([#2461](https://github.com/sokolaidev/maf-extensions/issues/2461)) ([63cf621](https://github.com/sokolaidev/maf-extensions/commit/63cf621a4fa831605177095bd1e298eb9dd27b18))

## [0.10.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.10.0...maf-compaction-v0.10.1) (2026-11-04)


### Fixes

* **maf-compaction:** keep a record merge or rewrite only if it also keeps the records' values ([#2456](https://github.com/sokolaidev/maf-extensions/issues/2456)) ([450d646](https://github.com/sokolaidev/maf-extensions/commit/450d6466ef04df06966bda3bc5c0e835121d3a84))
* preserve provenance and provider lifetimes on MAF 1.24 ([#2344](https://github.com/sokolaidev/maf-extensions/issues/2344)) ([4ff8a3d](https://github.com/sokolaidev/maf-extensions/commit/4ff8a3d310f7ec26a9bcd7858bdec46da03f5f49))

## [0.10.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.9.0...maf-compaction-v0.10.0) (2026-10-27)


### Features

* adopt MAF 1.23 and MCP 2 across the suite ([#2140](https://github.com/sokolaidev/maf-extensions/issues/2140)) ([9ea47ea](https://github.com/sokolaidev/maf-extensions/commit/9ea47eac75a81ef01361a99bc405465fb54733ac))

## [0.9.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.8.0...maf-compaction-v0.9.0) (2026-10-26)


### Features

* **compaction:** add fenced saves, session branching and persistence hooks ([#2203](https://github.com/sokolaidev/maf-extensions/issues/2203)) ([99284ae](https://github.com/sokolaidev/maf-extensions/commit/99284ae1281387aecfd875ece1bd3f8f32dbae66))

## [0.8.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.7.1...maf-compaction-v0.8.0) (2026-10-25)


### Features

* **compaction:** load and save sessions around complete agent requests ([#2169](https://github.com/sokolaidev/maf-extensions/issues/2169)) ([923e0ea](https://github.com/sokolaidev/maf-extensions/commit/923e0ea3b98e0cbe93451346a1b1358fe5ce6c2c))


### Fixes

* **compaction:** replay user summaries when hosts resend original history ([#2157](https://github.com/sokolaidev/maf-extensions/issues/2157)) ([a4fe368](https://github.com/sokolaidev/maf-extensions/commit/a4fe3686102069270ba67f1c12db13c6011dc5f8))

## [0.7.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.7.0...maf-compaction-v0.7.1) (2026-10-24)


### Fixes

* **compaction:** keep completed requests visibly answered after shedding ([#2149](https://github.com/sokolaidev/maf-extensions/issues/2149)) ([ab0d4af](https://github.com/sokolaidev/maf-extensions/commit/ab0d4af1738495d863e196336ceb7e147ecc4935))
* **compaction:** retry truncated recall and batch no-record overflow ([#2147](https://github.com/sokolaidev/maf-extensions/issues/2147)) ([4d21c31](https://github.com/sokolaidev/maf-extensions/commit/4d21c314ec36b4d8ffbeb7c2bc9d830529b8d8c1))

## [0.7.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.7...maf-compaction-v0.7.0) (2026-10-24)


### Features

* **compaction:** allow per-call instructions for pinned recall records ([#2121](https://github.com/sokolaidev/maf-extensions/issues/2121)) ([da0711c](https://github.com/sokolaidev/maf-extensions/commit/da0711c63570c0801bd2adc3a28371a6f293c5eb))
* **compaction:** preserve_prompt_cache recall ask that keeps tools and tool_choice ([#2117](https://github.com/sokolaidev/maf-extensions/issues/2117)) ([6cfba96](https://github.com/sokolaidev/maf-extensions/commit/6cfba96330d162d9774ad94d18f3e0376d25b379))


### Fixes

* **compaction:** leave headroom after overflow shedding ([#2124](https://github.com/sokolaidev/maf-extensions/issues/2124)) ([0969fdd](https://github.com/sokolaidev/maf-extensions/commit/0969fdda89aeb1f51c97eb19ae5d96c23b24b58d))
* **compaction:** reject refused recall records and limit requests to tool results ([#2123](https://github.com/sokolaidev/maf-extensions/issues/2123)) ([733dea1](https://github.com/sokolaidev/maf-extensions/commit/733dea1e89c98b086f8d9bbd3546f1a68b573fa9))

## [0.6.7](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.6...maf-compaction-v0.6.7) (2026-10-23)


### Fixes

* **compaction:** disable value-free recall pins when re-forcing is off ([#2109](https://github.com/sokolaidev/maf-extensions/issues/2109)) ([809069c](https://github.com/sokolaidev/maf-extensions/commit/809069ca7b28f5c64df51bdf63d198ea902e4321))

## [0.6.6](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.5...maf-compaction-v0.6.6) (2026-10-23)


### Fixes

* **compaction:** retain recall targets for backoff after overflow shedding ([#2103](https://github.com/sokolaidev/maf-extensions/issues/2103)) ([c6c9e6c](https://github.com/sokolaidev/maf-extensions/commit/c6c9e6c81d36369465e99f285c4cab7d8c368d39))

## [0.6.5](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.4...maf-compaction-v0.6.5) (2026-10-21)


### Fixes

* **compaction:** fall back to prompt recall for wrapped tool-choice errors ([#2091](https://github.com/sokolaidev/maf-extensions/issues/2091)) ([2c10f2c](https://github.com/sokolaidev/maf-extensions/commit/2c10f2c61619658d7e284afc89e3e5206cafb9dd))

## [0.6.4](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.3...maf-compaction-v0.6.4) (2026-10-21)


### Fixes

* **compaction:** strip stale recall prompts and accept structured records ([#2084](https://github.com/sokolaidev/maf-extensions/issues/2084)) ([030e9fa](https://github.com/sokolaidev/maf-extensions/commit/030e9fa969d6655a54b838252f436669cda355ef))

## [0.6.3](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.2...maf-compaction-v0.6.3) (2026-10-20)


### Fixes

* **compaction:** put prompted recall last and advertise only the recall tool ([#2072](https://github.com/sokolaidev/maf-extensions/issues/2072)) ([fedb765](https://github.com/sokolaidev/maf-extensions/commit/fedb765ac00be7a40438b2aa6c1f5d0715019dc6))

## [0.6.2](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.1...maf-compaction-v0.6.2) (2026-10-20)


### Fixes

* **compaction:** request recall by prompt when tool choice is unsupported ([#2068](https://github.com/sokolaidev/maf-extensions/issues/2068)) ([e2ce91a](https://github.com/sokolaidev/maf-extensions/commit/e2ce91a00f32008a2d7f5fcd4bbe0e207351f13c))

## [0.6.1](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.6.0...maf-compaction-v0.6.1) (2026-10-19)


### Fixes

* **compaction:** preserve replies, honor summary options, and back off value-free recall ([#2042](https://github.com/sokolaidev/maf-extensions/issues/2042)) ([8fd2b51](https://github.com/sokolaidev/maf-extensions/commit/8fd2b51b50291393f68f4431697c99018d00a5ad))

## [0.6.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.5.0...maf-compaction-v0.6.0) (2026-10-18)


### Features

* support MAF 1.22 and distinguish recall call occurrences ([#1963](https://github.com/sokolaidev/maf-extensions/issues/1963)) ([7c0194c](https://github.com/sokolaidev/maf-extensions/commit/7c0194c293bef15753b952e10318dbb7e122181b))

## [0.5.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.4.0...maf-compaction-v0.5.0) (2026-10-18)


### Features

* **compaction:** allow host-controlled shortening of labelled and mixed tool results ([#2001](https://github.com/sokolaidev/maf-extensions/issues/2001)) ([c61b2cd](https://github.com/sokolaidev/maf-extensions/commit/c61b2cdc6f7e75258f3b2cbf20fef08fe468ac33))
* **compaction:** budget request overhead, chunk summaries and retry malformed recall ([#2008](https://github.com/sokolaidev/maf-extensions/issues/2008)) ([240e0dd](https://github.com/sokolaidev/maf-extensions/commit/240e0ddbd8e0b3517762a9484d8d8a27d948a991))


### Fixes

* **compaction:** persist summary cooldowns across session restores ([#2012](https://github.com/sokolaidev/maf-extensions/issues/2012)) ([7beef82](https://github.com/sokolaidev/maf-extensions/commit/7beef826d2c8e9567ccb000b5cf204f02bad4120))

## [0.4.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.3.0...maf-compaction-v0.4.0) (2026-10-16)


### Features

* **compaction:** add user-summary timeouts and failure backoff ([#1984](https://github.com/sokolaidev/maf-extensions/issues/1984)) ([087fc77](https://github.com/sokolaidev/maf-extensions/commit/087fc7798afbb274cb42d962fc3dd4a2bcae7443))

## [0.3.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.2.0...maf-compaction-v0.3.0) (2026-10-15)


### Features

* **compaction:** preserve and budget media with optional descriptions ([#1942](https://github.com/sokolaidev/maf-extensions/issues/1942)) ([1403ac0](https://github.com/sokolaidev/maf-extensions/commit/1403ac07c7c4b2be064ffc5ad0edeef2a215d908))
* support MAF 1.21 across sandbox and compaction packages ([#1900](https://github.com/sokolaidev/maf-extensions/issues/1900)) ([ff70c0d](https://github.com/sokolaidev/maf-extensions/commit/ff70c0da983032c8aa6efcdeaa4f586183ffddec))


### Fixes

* **compaction:** bound recall retries and prevent oversized prompts ([#1880](https://github.com/sokolaidev/maf-extensions/issues/1880)) ([16a3c53](https://github.com/sokolaidev/maf-extensions/commit/16a3c53bcea7f1f4f1ba012b9d9ffe4d4abff436))
* **compaction:** bound summarizer input to a configurable budget ([#1903](https://github.com/sokolaidev/maf-extensions/issues/1903)) ([53f93ff](https://github.com/sokolaidev/maf-extensions/commit/53f93ffb5cad2ea1297f30483816c2afe014e900))
* **compaction:** send shortened tool results to model providers ([#1940](https://github.com/sokolaidev/maf-extensions/issues/1940)) ([7a2c30f](https://github.com/sokolaidev/maf-extensions/commit/7a2c30f75ae50aaa233581504b7704aefbd039d2))
* **compaction:** stop forcing recall when providers ignore or reject the pin ([#1941](https://github.com/sokolaidev/maf-extensions/issues/1941)) ([50c38b3](https://github.com/sokolaidev/maf-extensions/commit/50c38b3347ca936d7c3905f528f4810137a32cda))
* release recorded table rows using the configured record target ([#1893](https://github.com/sokolaidev/maf-extensions/issues/1893)) ([b5e756d](https://github.com/sokolaidev/maf-extensions/commit/b5e756d6a8c80cd7095a3f7878e708611c04b0c5))

## [0.2.0](https://github.com/sokolaidev/maf-extensions/compare/maf-compaction-v0.1.0...maf-compaction-v0.2.0) (2026-10-11)


### Features

* **compaction:** persist per-session state for shared-agent compaction ([#1830](https://github.com/sokolaidev/maf-extensions/issues/1830)) ([23eae15](https://github.com/sokolaidev/maf-extensions/commit/23eae15d9ff2bd6d29d679aa4d8011cd2c2c8820))


### Documentation

* **compaction:** condense strategy docstrings to their contracts ([#1810](https://github.com/sokolaidev/maf-extensions/issues/1810)) ([1a87cbd](https://github.com/sokolaidev/maf-extensions/commit/1a87cbd3796ab6e337274f8d45b11858eb8b0f06))

## 0.1.0 (2026-10-06)


### Features

* add maf-compaction, prompt-cache-aware compaction strategies for Microsoft Agent Framework ([#1759](https://github.com/sokolaidev/maf-extensions/issues/1759)) ([ba6238c](https://github.com/sokolaidev/maf-extensions/commit/ba6238c01f33b4ad7806998c250c821eacd6d340))
