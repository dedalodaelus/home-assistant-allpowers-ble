# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
the project uses [Semantic Versioning](https://semver.org/).

## [1.4.1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.4.0...1.4.1) (2026-12-31)


### Bug Fixes

* align pytest-xdist with Home Assistant fixture ([#707](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/707)) ([90635aa](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/90635aa4d9248f726539a718d5abb1bb2ec3d7e3))
* **ble:** bind output confirmation to the issuing validation contract ([#702](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/702)) ([65a0451](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/65a0451860549fa7700373c821f6956594dffe94))
* **ble:** cap transport release retry exponent ([#718](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/718)) ([97d7616](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/97d76164ec5113dc311fb4c9413fd65ef8f9c6ad))
* **ble:** prevent active polling of known passive S700 devices ([#733](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/733)) ([99afb16](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/99afb160fbff55bf418178374249ce4ac60eed5c))
* **ble:** publish freshness expiry after maintenance awaits ([#734](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/734)) ([4ec47b3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4ec47b3340f765d792bd101f2e47a6085acc724c))
* **ble:** publish session revocation before transport cleanup ([#731](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/731)) ([b665d7a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b665d7ac14b2da748941fd2e17ee4d4913753a82))
* **ble:** recover probe reservations after confirmed transport loss ([#725](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/725)) ([feeb896](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/feeb8964ff0f5ec0a8e6e55141237688ced6cf60))
* **ble:** recover runtime sessions after proxy loss without overlapping transports ([#706](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/706)) ([e0b3878](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/e0b38782f760e12e539dda4aa80d2c44aac628bd))
* **ble:** require current-session evidence for identity conflict resolution ([#736](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/736)) ([b3652cc](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b3652cc0c4a5bbeee46f7a50c11eadf6700e8dff))
* **ble:** revoke write authority after failed platform unload ([#701](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/701)) ([d1330a1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/d1330a12389b896f95843e3e20e96086da3d8709))
* **ci:** align uv with Home Assistant 2026.11.3 ([#714](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/714)) ([a5249c0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a5249c001d29ccc2b90de7c5ba3409502a887e5d))
* **hil:** confirm candidates under issuing contract ([#719](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/719)) ([c5aae89](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/c5aae8927fc4f86bb399052b1a3a09552c19c387))
* **hil:** derive capability responses from one session snapshot ([#735](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/735)) ([ccc3a04](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/ccc3a04f6d0207f650a8403343e143a7a2b6e159))
* **hil:** guarantee capture cleanup during output execution and restoration ([#715](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/715)) ([7d83b65](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/7d83b65bcf30beed041596d026b3837b3bc9820b))
* **hil:** warn about unrestored outputs when scenario progress cannot be saved ([#717](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/717)) ([4de95e7](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4de95e782dcda0a319415c553b820e37cf73aca6))

## [1.4.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.3.2...1.4.0) (2026-12-25)


### Features

* **ble:** add experimental AC/DC opt-ins for AP R1500 LITE ([#648](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/648)) ([610585f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/610585f7ba52e9d2ffc1ba75f2732f49dc4fef0f)), refs [#499](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/499)
* **ble:** add experimental AP S700 V2.0 telemetry and AC/DC opt-ins ([#652](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/652)) ([54e1810](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/54e1810553320a29522668a3dcee4b7a7499522a))
* **ble:** verify and document experimental AP S300 telemetry-only support ([#650](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/650)) ([1f31476](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/1f31476aa8d7d9b9f4518ccbc3212e99a2fc865f))
* **ci:** group promotion PR commits by Conventional Commit type and scope ([#593](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/593)) ([ee6c85a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/ee6c85ab0e4112b890fa4659cb50ca9ecf87d6df))
* **devcontainer:** add Codex tooling and opt-in signed Git workflow ([#442](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/442)) ([4e0a5dc](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4e0a5dc356e54db6a8453231e45b8c20c0fb7886))
* **devcontainer:** add credential-free development base ([#440](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/440)) ([fb371f7](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/fb371f71f8b77f8b7aa7d407f788f9343fab32a5))
* **diagnostics:** expose sanitized session and recovery context ([#622](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/622)) ([0154358](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0154358df2eea14e721b82d38e412a10b2f85467))
* **ha-upgrade:** diagnose preparation blockers ([#534](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/534)) ([4ed502d](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4ed502db91fbd39a871211f6973404dbee6c050b))
* **ha-upgrade:** link and reconcile advisory proposals ([#535](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/535)) ([9a98d1a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9a98d1ad8696fe23c95c971590c1b19c07cc7b56))
* **ha-upgrade:** publish prepared upgrade PRs before compatibility CI ([#541](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/541)) ([d2098a3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/d2098a39a1e3f7cae0b0a156810ebb77fb311ebf))
* **ha-upgrade:** safely supersede pending upgrades ([#592](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/592)) ([8e391a7](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/8e391a7b29f8e0beb7dd37b90a5fcf7ecb71d508))
* **ha-upgrade:** synchronize supported HA baseline ([#533](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/533)) ([4ed5e5b](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4ed5e5bf94fb39e83e59d7992caabfb22ca18451))
* **quality:** allow exact-path module size exceptions ([#599](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/599)) ([a15c919](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a15c91942d0a10c1e28ec214945a9d2490cc5f4e)), refs [#597](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/597)


### Bug Fixes

* **ble:** bound maintenance status poll retries ([#594](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/594)) ([419b98a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/419b98a561f4fb1125db0a02d194ea5378b57a4c))
* **ble:** bound reconnect retries under recurring advertisements ([#591](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/591)) ([a568516](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a5685161622dd41b1344123550c66a3a67af9609))
* **ble:** bound runtime GATT initialization ([#452](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/452)) ([70da117](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/70da117aa0a61d34f56d2fd817d4e2c17227027d))
* **ble:** enforce probe deadlines and retain transport ownership ([#582](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/582)) ([62a39de](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/62a39de65fd8ce65bb9d71aeeaec8b8e8f39883b))
* **ble:** require explicit semantic validation for writable profiles ([#643](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/643)) ([e512b34](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/e512b34105db2d98c451ff0f52dcbadc9df8fa4a))
* **ble:** retain runtime lease during acquisition ([#600](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/600)) ([fc4fe66](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/fc4fe66ef9a407dcf4532030f264c831ff69d522))
* **ble:** revalidate queued write authorization ([#575](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/575)) ([2fad99e](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/2fad99ec3b165a99584d04b1f71d253c5ef8dc24))
* **ble:** revalidate session identity at deferred disconnect and readiness boundaries ([#588](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/588)) ([7881cdc](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/7881cdc15ff3217c7c662fd3ad626de4afb1fb48))
* **ci:** expose upgrade venv tools to system hooks ([#508](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/508)) ([c65426d](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/c65426d7ac3adca890a1a475341e352a36f446df))
* **ci:** preserve JUnit testcase identity counts ([#586](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/586)) ([1661b13](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/1661b1360d8b05eef39be0b62514c6a50bcf82ea))
* **ci:** publish coordinated HA upgrades with verified GitHub App commits ([#515](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/515)) ([f902909](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f902909f3daf6eba4f08f6d41c0d52e0b7342005))
* **ci:** refine change-aware validation by consumer impact ([#604](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/604)) ([26f9abc](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/26f9abca7ba8b1bb2334a628ccbf62bccf44de12))
* **ci:** require successful conclusions for merge checks ([#574](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/574)) ([66d4bf9](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/66d4bf90cd56b3e4ab28915fb16eb1ff7d32656b))
* **ci:** validate integrated devel revisions ([#576](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/576)) ([fbf0ce7](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/fbf0ce7aaad9470369a27f10a95e0b2d47f79435))
* **config-flow:** revalidate device uniqueness before committing ([#577](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/577)) ([22151f1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/22151f155909acffddea0c5a6d3e89a10a72aa53))
* **deps:** verify installed managed Home Assistant stack ([#561](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/561)) ([#587](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/587)) ([ab6151c](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/ab6151c615440a8387710fd99ad81d5dd5933c45))
* **entities:** construct device info with observed versions ([#626](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/626)) ([7521edb](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/7521edb266ad7fae6ca638030d4fced10066ffc5))
* **ha-upgrade:** retry stale PR head reads after publishing ref ([#560](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/560)) ([2861eca](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/2861ecab88aebff6f1f7f5a2c4d118862255fbbe))
* **hil:** align standalone model validation ([#611](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/611)) ([3ff817a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3ff817adc34ed8cc0ca796f74d2229fd5429418f))
* **hil:** enforce semantic cross-evidence consistency in archive verification ([#616](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/616)) ([0b6a22c](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0b6a22cb407e3b3a120def7e59f1ebcc0aed693f))
* **hil:** enforce the hacs.json Home Assistant minimum in preflight ([#644](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/644)) ([4ddbd70](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4ddbd70b869de89c94bbee9699e08c0f55b9dac6))
* **hil:** fingerprint the complete installed integration package ([#583](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/583)) ([bc366c3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/bc366c3dfeeaf71310539eb6e514c87fd1dba617)), refs [#542](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/542)
* **hil:** preserve canonical settings revisions ([#612](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/612)) ([bf4c212](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/bf4c21257f1a07f57605131d56e4d6a551b64108))
* **i18n:** label every options section and illustrate AC/DC options ([#654](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/654)) ([3d6ce10](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3d6ce10dee3b24513174932ba78e6beea88720eb))
* **merge-gate:** validate workflow identity for each required check ([#483](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/483)) ([11f2bc2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/11f2bc29ed5178bc2cf53a7719f7e6e3f0f87af1))
* **quality:** report duplicate-code findings cross-scope ([#511](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/511)) ([1b2edf4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/1b2edf4af8562b27c86e54bf42411d0e88af5c46))
* **release:** bind assets to validated candidates ([#618](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/618)) ([8ec49fd](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/8ec49fd0989033e92c91697895813157ed7739aa))
* **release:** constrain cleanup to owned artifacts ([#579](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/579)) ([90ca94a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/90ca94ae403185743969d15f0b83c49d0c1ca22d))
* **release:** include license notices in the HACS archive ([#584](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/584)) ([b225edb](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b225edbece4f0b8c4b71d34e453c8e1f97587d5b))
* **repairs:** count completed no-route failures ([#613](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/613)) ([ca88a8a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/ca88a8a171445c2bc8c4b4c1889f46f9f82c9819))

## [1.3.2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.3.1...1.3.2) (2026-11-30)


### Bug Fixes

* **docs:** refresh user-facing README and installation for Marketplace ([#432](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/432)) ([9bfbccf](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9bfbccf1236b0084768297c6929af2d2bf64115d))

## [1.3.1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.3.0...1.3.1) (2026-11-29)


### Bug Fixes

* classify watchdog expirations by packet freshness ([#420](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/420)) ([775a27a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/775a27a595bf84ae6e0708c5e8e7c06f918decc4))
* declare config-entry-only configuration schema ([06eb481](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/06eb48118420dff8d687f004402182cc3a87acdb))
* declare config-entry-only configuration schema ([586e7ec](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/586e7ec9245efc24734b54d8aa5783a13032f28f)), closes [#417](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/417)
* **hil:** disambiguate probe flows and expired captures ([#423](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/423)) ([66dd998](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/66dd998ed0940d804e07c526811e52d2cc76f8e9))
* make recovery lookahead conservative ([0d30ba4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0d30ba4099129f38323781e738abc8c198dbf614))
* preserve plausible fragmented status frames ([6fdfa73](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/6fdfa73a5d34e35b6781ebbcf95a65c7d329591b))
* preserve settings keepalive retry backoff ([#425](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/425)) ([c05ce68](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/c05ce6852a2893fd6bc8070b79c3cc468d93f174))
* recover incomplete notification streams ([c9d55c8](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/c9d55c8337321034b8643d6345e4df6960361529))
* recover incomplete notification streams ([c254939](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/c254939bf939c7c6a864465e04a5f2a63c95ef75))
* **registry:** preserve shared devices during reconfiguration ([#424](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/424)) ([69d79e2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/69d79e25c5ca8fed22dd183ce79f98ce6121477a))
* supervise unexpected BLE runtime task exits ([#426](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/426)) ([a8addf4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a8addf4fbc63e517e3e856742a9479b2fe90e22f))

## [1.3.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.2.0...1.3.0) (2026-11-28)


### Features

* add guided HIL evidence import and schema v2 ([#259](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/259)) ([5a3b9e8](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/5a3b9e82a46f153f60c329b2094607eccf2f4130))
* add interactive Bronze evidence review ([#331](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/331)) ([8d2318f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/8d2318f79201acd994dad7d90f1d9caab222a11a))
* **ci:** simplify devel to main promotion ([#239](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/239)) ([#244](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/244)) ([fe43a7e](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/fe43a7e054dd69cfb7744e6dbed25610d237385e))
* **ci:** sync main into devel with reviewed PRs ([#396](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/396)) ([dee9f03](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/dee9f03bc4a50cbbc0673ed16293199389fa6e90))
* declare HACS integration categories ([#287](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/287)) ([3f9393a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3f9393a607a13426953311edc662af3724f34a38))
* enforce per-feature hardware capabilities in HA entities and BLE client ([#267](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/267)) ([#278](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/278)) ([aa67be1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/aa67be193ca910c2bededa10aba24aae8bde9126))
* **hil:** add capability-aware Bronze/Silver/Gold plans ([#302](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/302)) ([7c2b64b](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/7c2b64ba007527f41719ea84af3649fcc23cb828))
* **hil:** add contributor onboarding wizard ([#319](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/319)) ([9997b72](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9997b7205fe7219df708e665e73c674f226a2e1a))
* **hil:** add declarative scenario planning ([#242](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/242)) ([2f04fd5](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/2f04fd55ce266623cdab6d68542a68fcc880df82))
* **hil:** add portable read-only HIL preflight CLI ([#228](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/228)) ([369b801](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/369b8012bfd70f215aad2d3b2a6dda3805e6d17c))
* **hil:** add privacy-safe reports and exports ([#249](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/249)) ([789f4c1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/789f4c1037cdf1e8fe4a1e899defa1f18276a425))
* **hil:** add short read-only stability observation ([#320](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/320)) ([9c337dc](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9c337dc140b536f3b986663181eb08b022c26324))
* **hil:** add transaction-safety rehearsal and guarded cleanup ([#247](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/247)) ([559b608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/559b608ef7a6d711762ced6aa2e6b1bfb69a4b35))
* **hil:** calculate hardware support tiers ([#300](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/300)) ([91cbf84](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/91cbf84f19e3cf56b122466e094c3512413002d6))
* **hil:** clarify route-aware manual reconnect guidance ([#382](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/382)) ([a9ef534](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a9ef5340d499dae3dbab3fe9e8287377c8ab5a09))
* **hil:** distinguish operator attestation from independent review ([#359](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/359)) ([0913f80](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0913f806f317dc8a311cdd1f08cfa2df896ffef6))
* **hil:** enable Silver and Gold onboarding ([#348](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/348)) ([59e571f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/59e571f9e6336ca61816accb3b410d053477b727))
* **hil:** execute guarded candidate write grants ([#279](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/279)) ([40b2713](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/40b2713343a67fc8059a515715a6a524932f6c6e))
* **hil:** expose session-scoped BLE notification freshness ([#325](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/325)) ([548d93d](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/548d93dadfd46e9a8c15d2b92afa0d673043db5b))
* **hil:** gate onboarding with verified evidence and PR handoff ([#338](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/338)) ([070e13b](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/070e13b5a146613ff23272cc3d858a5a93c1430c))
* **hil:** gate soak on settings keepalive state ([#301](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/301)) ([f2d3d38](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f2d3d382a139c1a9d4487992dc6fc160f07c8021))
* **hil:** guide settings preflight and ECO reversal ([#263](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/263)) ([#316](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/316)) ([5572907](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/55729079b93ed55cd10b37f6330e0068e7087b94))
* **hil:** make evidence expiry opt-in ([#297](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/297)) ([f408b9f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f408b9f644a883586dfede05115ca0d6056c83d7))
* **hil:** make onboard handoff and reports accurate for solo-operator evidence ([#360](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/360)) ([f549b3e](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f549b3ee5b98c106b7bd2d3f96b18c8722345de9))
* **hil:** opt-in bounded GATT trace capture ([#229](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/229)) ([#236](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/236)) ([0825f78](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0825f782f7e74a95fdf63dc0bbd5bc8bea345287))
* **hil:** report vendor app stability and recovery ([#262](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/262)) ([a4df966](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a4df966c8838a0d3c37450bedc154c745ca15a15))
* **hil:** review safe-disabled Gold exclusions ([#351](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/351)) ([#361](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/361)) ([0f6f3b4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0f6f3b4d1fc1b298506228dd81e766b241eb0470))
* **hil:** review Silver and Gold qualification evidence ([#343](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/343)) ([53b606b](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/53b606bebb6518856299456290ac60d030b55bca))
* **hil:** scope qualification by feature and observed route ([#290](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/290)) ([76936ee](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/76936eed6816f3c14d324bb04a6852d78e116466))
* **hil:** verify installed integration build against runner checkout ([#261](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/261)) ([e4d181f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/e4d181f797e9ca6d1b0ded571431c618859ae848)), closes [#260](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/260) [#260](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/260)
* **model-support:** define per-model feature capabilities ([#277](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/277)) ([4e077b2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4e077b281763f4b90e8c45ebad5ab01c08108606))
* propose coordinated Home Assistant upgrades ([#311](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/311)) ([#314](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/314)) ([15dbdf4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/15dbdf469159ef1fda73aaac00e7537d1bf2b405))


### Bug Fixes

* allow HIL acquisition before repository handoff ([#362](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/362)) ([558627f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/558627f0890fceca90602124adbc7649545a6004))
* **ble:** disconnect client on connection setup cancellation ([#224](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/224)) ([#226](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/226)) ([b9c2f57](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b9c2f57225e503fbcac6190f1a4142cdb90452ac))
* **ble:** disconnect probe client after notification cleanup errors ([#220](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/220)) ([f8a73a7](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f8a73a7b43529f6f63a46a9e16d824d8854736f2))
* **ble:** validate GATT properties and select supported write mode ([#223](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/223)) ([7e35ceb](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/7e35ceb3ffc0aad096980d20f30c21aa6fc267f5))
* **ble:** validate required GATT characteristics belong to FFF0 ([#225](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/225)) ([#233](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/233)) ([3dbe6a9](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3dbe6a9b178484bce70a9153a7d8fa839992f95e))
* decouple standalone HIL CLI from Home Assistant imports ([#327](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/327)) ([f56796b](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f56796b8830e89e028a13734e7944d75b2baa74c))
* **hil:** accept capture-bound fresh status for Bronze ([#346](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/346)) ([769f4a9](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/769f4a9de6e845cfc2b909b8692261a5a0119954))
* **hil:** accept null generation on capture stop ([#347](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/347)) ([9867731](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9867731901951a6c8667cf83bc6b19e304977d99))
* **hil:** map light scenario evidence to canonical feature ([#376](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/376)) ([262f773](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/262f773c2d80c3d3a1245ed60533632da0b79f19))
* **hil:** support localized refresh button IDs ([#344](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/344)) ([e5c5c4d](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/e5c5c4d97dbbc7f171f53a288ec78745db3991f2))
* preserve HIL handoff after offline review resume ([#365](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/365)) ([72610c2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/72610c29d9a19e8f667623af28886124eda5d47a))
* rerun merge gate after PR edits ([#295](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/295)) ([b6bf6bd](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b6bf6bd4622125967649837468913403890ab0b7))

## [1.2.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.1.2...1.2.0) (2026-10-31)


### Features

* support VOLIX P1800 (hardware revision 0.3) ([#195](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/195)) ([e7ba6a1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/e7ba6a194214e5985071706252c61cb6419cf256))


### Bug Fixes

* **ble:** preserve verified device identity across proxy advertisements ([#199](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/199)) ([4ed760f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4ed760f940fd830bd098b088fb1ddc4e140485a1))
* **ble:** prevent unsafe dependent writes and lost command confirmations ([#198](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/198)) ([b460f7c](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b460f7c6fb31e7e2e93e5ed585626dbf2282d3b9))
* ensure config-entry reload compatibility with Home Assistant 2026.12 ([#204](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/204)) ([74ba2a5](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/74ba2a5949fbd5096416a1cb981f781c27ec5e3d))

## [1.1.2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.1.1...1.1.2) (2026-07-29)


### Bug Fixes

* **ble:** reduce BLE connection retry latency ([#150](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/150)) ([a949133](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/a949133a0686ccfa6761ced3df34b5e83b58ca7c))
* **ble:** wake retries from fresh advertisements ([#152](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/152)) ([f4b6244](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f4b62446e66f3a9cea48725a26ac9222681567ba)), closes [#144](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/144)
* **client:** back off failed settings keepalives ([#151](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/151)) ([2786d1a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/2786d1a0f449bb4df3d20ef1e995243cbebf433d))

## [1.1.1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.1.0...1.1.1) (2026-07-29)


### Bug Fixes

* prevent automatic settings keepalive starvation ([#146](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/146)) ([d1705a9](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/d1705a9f358a8a0282bf90fbbe9f7a43648d0790)), closes [#140](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/140)
* skip redundant probe on same-address reconfigure ([#136](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/136)) ([aa23d27](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/aa23d27ad111f571275636cbba3985c05beeb3fb))

## [1.1.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/1.0.0...1.1.0) (2026-07-28)


### Features

* **branding:** refresh integration assets and add dark theme icons ([#132](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/132)) ([0e497ad](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0e497ad0ff838df3a56a90b5e44e334d77cf8f44))


### Bug Fixes

* **model-support:** replace verified R600 signature with hw 0.3 ([#130](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/130)) ([34aa40d](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/34aa40d8c95382bd729cef19abbbc76e665afd47)), closes [#129](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/129)

## [1.0.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.3.1...1.0.0) (2026-07-28)


### ⚠ BREAKING CHANGES

* project reaches stable 1.0.0 contract

### Features

* add HIL qualification gate and runbook ([#125](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/125)) ([df4a85f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/df4a85fd9c7a251bef6836a1b5e94337abd1ccd6)), closes [#54](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/54)
* add persistent Home Assistant Repairs for actionable BLE failures ([#122](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/122)) ([b8ecd32](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b8ecd3266ff3a5d84e948733500c76060ae0ad3b)), closes [#53](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/53)
* **config-flow:** add reconfigure flow for mutable entry updates ([#123](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/123)) ([d91638c](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/d91638c48f3d7412817a6c6e548c27fbef1dce81)), closes [#52](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/52)


### Bug Fixes

* **ci:** allow main-&gt;devel changelog sync in merge gate ([#121](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/121)) ([792b6c3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/792b6c35b3b95028ce8b0dcb63872c7312d48c2f))
* formalize 1.0 quality readiness contract ([#126](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/126)) ([3f16c26](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3f16c261b6b71223edd010e97a04df80358aefb5)), closes [#55](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/55)


### Miscellaneous Chores

* declare stable 1.0 line ([24e58af](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/24e58afc94eb57da41d802524cfbe296d1ca2af5))

## [0.3.1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.3.0...0.3.1) (2026-07-27)


### Bug Fixes

* **ci:** allow CHANGELOG.md in main-to-devel sync PRs ([#113](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/113)) ([40e08e3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/40e08e31ee02a711adee72e3fb627891ca86890a))
* **merge-gate:** simplify CHANGELOG.md edit policy for devel branch ([18766bf](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/18766bf3fd4281842b7e2bb8520287a36b4441ad))

## [0.3.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.2.0...0.3.0) (2026-07-27)


### Features

* **ci:** add real Home Assistant lifecycle harness tests ([#101](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/101)) ([5f06d81](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/5f06d81702271e0ad2cf34436e75cc27b4f8fce4))


### Bug Fixes

* **ci:** allow release-please to main only for bot authors ([#109](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/109)) ([4a792c4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4a792c454277aa9c7ee44e69a76666e0310c5c03))
* **ci:** enforce devel/main promotion and hotfix PR policy ([#98](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/98)) ([f448825](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f4488257edf81144dade637b3d319f5797610fc1))
* **ci:** harden merge-gate as single required ruleset check ([#99](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/99)) ([3bf6e58](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3bf6e58afc0b2cfaa8f6382348d9808b9430e9ab)), closes [#47](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/47)
* **ci:** harden release metadata validation and publication flow ([#103](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/103)) ([51f986a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/51f986adeddbd19572f5fc995f03ef23b6a5e6d4)), closes [#49](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/49)
* **ci:** pin third-party actions and reduce workflow permissions ([#104](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/104)) ([0520f64](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0520f64dab61ec0ce6bf733cc26fc9a1abe1c3ca))
* **client:** enforce capability guards for runtime writes ([#97](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/97)) ([aba01e9](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/aba01e92b01d5974dee4d2ba9bd7a45e2ae5c3e5))
* **entities:** add dynamic control entities after capability upgrades ([#105](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/105)) ([6ced2fc](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/6ced2fc27abac15ea2b857c0f027f70f62e22925)), closes [#93](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/93)
* harden static-analysis baseline and enforce pre-commit parity ([#100](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/100)) ([8dfe44f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/8dfe44f137d9fdcb04252af10ef5457a2d891d6e))

## [0.2.0](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.6...0.2.0) (2026-07-26)


### Features

* **config-entry:** add baseline migration to schema 1.1 ([#81](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/81)) ([5f6e28a](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/5f6e28a698a3a1bccfa920c7ee790762d5483184))
* **config-flow:** section options flow and field-level errors ([#85](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/85)) ([cf67f40](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/cf67f40e4247432628fe076be013e2622ceab3bc))


### Bug Fixes

* **coordinator:** refresh device registry metadata from valid settings ([#86](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/86)) ([1f645cd](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/1f645cd639fd5f84b155fb41d8e5d72dc7ebc7d1)), closes [#44](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/44)
* **docs:** align safety guarantees and user workflows ([#84](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/84)) ([9cde9b2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9cde9b2f4c2d3da345c205da6926a61eacbc0caa))
* **entities:** correct input/output binary sensor semantics ([#82](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/82)) ([45ff32b](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/45ff32be04f7caf9b56711f7ab333775c9829e43))
* **entities:** normalize BLE command failures into translated HA errors ([#79](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/79)) ([35378ba](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/35378ba5306a39d934d0c5e1a16a41c598293422)), closes [#38](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/38)
* **security:** redact bluetooth identifiers recursively in diagnostics ([#80](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/80)) ([3aae1e2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/3aae1e233d1a239d4616ca3b40af632f118a1e9c))

## [0.1.6](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.5...0.1.6) (2026-07-26)


### Bug Fixes

* **metrics:** split parser discarded bytes from frame error counters ([#73](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/73)) ([9c69cf9](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/9c69cf97dfd7c58c4ec2f55115484e64cc800319)), closes [#36](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/36)
* **model-support:** enforce read-only capability profiles for experimental devices ([#74](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/74)) ([fe76ebf](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/fe76ebf1abdbf96888f193903602297d1654f309)), closes [#31](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/31)
* **protocol:** enforce semantic profile validation and safe output writes ([#75](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/75)) ([54fcb3e](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/54fcb3e583326184c4034b6cc5e1cde360fd4d53)), closes [#32](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/32) [#33](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/33)
* **protocol:** sanitize device names and harden stream decoder limits ([#72](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/72)) ([49a937f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/49a937f239776876f1d026913b8569633d0fc21a)), closes [#34](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/34) [#35](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/35)

## [0.1.5](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.4...0.1.5) (2026-07-25)


### Bug Fixes

* add reconnect jitter and RSSI debounce ([#68](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/68)) ([559e9ed](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/559e9edb36108438e07e4b78538c2e06695f1bb9)), closes [#28](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/28) [#29](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/29)
* enforce end-to-end probe timeout and map stage failures ([ede2084](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/ede2084fcd9ed7cf7106446034fef7a72176432d))
* split telemetry and transport watchdog resets ([6d81fc2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/6d81fc2fc9025b299af4d69b13bdc975038b80e0))


### Performance Improvements

* **client:** schedule maintenance loop by deadline wakeups ([#69](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/69)) ([f63d72f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f63d72f7c069b57e27a24d07e19595584940eb6f)), closes [#30](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/30)

## [0.1.4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.3...0.1.4) (2026-07-25)


### Bug Fixes

* keep settings keepalive activity scoped to settings writes ([347aa84](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/347aa84d0b63074f64bccfe1d1008c7287bc4780))
* keep settings keepalive activity scoped to settings writes ([e764ce3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/e764ce3a20fbe6fc275524b170094f40ffd2a371))
* replace write shadows with versioned command transactions ([2b4dad3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/2b4dad3c7d5e88a88ccf22f4ede67ac27695527f))
* replace write shadows with versioned command transactions ([0d9610f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/0d9610f92bbc14a4595c570200e895384432427b))
* scope BLE callbacks and readiness to active session generation ([f46ecbb](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/f46ecbbe2422830e1169f46a0af98ae331066b96))
* scope BLE callbacks to active session generation ([4d12044](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/4d120443994d85f2bd221a7f92ec1cf586fdce77))
* serialize BLE lifecycle operations with command writes ([91e2a99](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/91e2a99e71697b818f290927ce5578091b6856c7))
* serialize BLE lifecycle operations with writes ([55d4d86](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/55d4d867361e2b4d45c2505cc18b88dde940af13))

## [0.1.3](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.2...0.1.3) (2026-07-25)


### Bug Fixes

* **release:** trigger patch release for GA test ([#18](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/18)) ([1d5d21c](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/1d5d21c55f652b4df09d7bd312f51abd5c3e2def))

## [0.1.2](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.1...0.1.2) (2026-07-25)


### Bug Fixes

* Simplify error message for release tag validation ([b555d4f](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/b555d4ff9092781b78bbeac97ff16fea04cd6bcd))

## [0.1.1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.0...0.1.1) (2026-07-25)


### Bug Fixes

* correct manifest key alphabetical order ([724e5d1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/724e5d1cb4723c2768e15b00b746ec38cea2d3c0))
* remove unused already_configured from Spanish translation ([78c4bb4](https://github.com/dedalodaelus/home-assistant-allpowers-ble/commit/78c4bb42a107d41d6aa9cce81a31b4f1f43c1c27))

## [Unreleased]

## [0.1.0] - 2026-07-23

### Added

- HACS-compatible Home Assistant integration for ALLPOWERS BLE power stations.
- Automatic Bluetooth discovery, active GATT probing, and config flow.
- Home Assistant Bluetooth Proxy and local-adapter transport.
- R600 telemetry and safe output/settings controls.
- Sensors, binary sensors, switches, selects, buttons, and number entities.
- Reconnection, watchdog, state freshness, optional settings keepalive, and
  diagnostics.
- Independent protocol codec with incremental stream recovery.
- English and Spanish translations.
- Unit, transport, flow, entity, and diagnostics tests with branch coverage.
- GitHub Actions for CI, Hassfest, HACS, CodeQL, dependency review, conventional
  commits, and automated semantic releases.

[Unreleased]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare/0.1.0...HEAD
[0.1.0]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/releases/tag/0.1.0
