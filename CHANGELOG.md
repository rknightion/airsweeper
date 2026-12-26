# Changelog

## [0.5.0](https://github.com/rknightion/airsweeper/compare/v0.4.0...v0.5.0) (2026-12-26)


### Features

* browse calls from a shared harvest ([#178](https://github.com/rknightion/airsweeper/issues/178)) ([950c8d5](https://github.com/rknightion/airsweeper/commit/950c8d5bebc00e9772069319525020e8f9c583ba))
* browse conversations while a harvest is running ([#169](https://github.com/rknightion/airsweeper/issues/169)) ([0e2ee34](https://github.com/rknightion/airsweeper/commit/0e2ee34bff3ccc290399f6f90d3f7fc14ea0cb1c))
* carry sealed harvest results to a new release by reader ([#244](https://github.com/rknightion/airsweeper/issues/244)) ([469b0f7](https://github.com/rknightion/airsweeper/commit/469b0f780f745a9a96fb1839eb47d821c50af74e))
* list listen modes by family and show the subcommands ([#234](https://github.com/rknightion/airsweeper/issues/234)) ([43848bd](https://github.com/rknightion/airsweeper/commit/43848bd845e9b85720cd782c4ead27cfad622f85))
* load and validate local band plans ([#242](https://github.com/rknightion/airsweeper/issues/242)) ([6628415](https://github.com/rknightion/airsweeper/commit/6628415dfcd2d1173d3ce5352ee580f22379b9a8))
* offer a private messages snapshot and satellite picture gallery ([#291](https://github.com/rknightion/airsweeper/issues/291)) ([d11d38d](https://github.com/rknightion/airsweeper/commit/d11d38d8284b3339b3c0b5ddb2e981bb989c4410))
* recognise repeated UHF Gen2 reader queries in sweeps ([#281](https://github.com/rknightion/airsweeper/issues/281)) ([95328d1](https://github.com/rknightion/airsweeper/commit/95328d1a3725d500f8db96c334d9b70fcba587ee))
* report each recording and analysis during the demo ([#273](https://github.com/rknightion/airsweeper/issues/273)) ([a21438a](https://github.com/rknightion/airsweeper/commit/a21438aba15c390527cade20ccd30902132547c2))
* share one harvest between several machines ([#171](https://github.com/rknightion/airsweeper/issues/171)) ([d98253a](https://github.com/rknightion/airsweeper/commit/d98253a01b78fd721ea147a3cb8fada4a7bf589f))
* show local worker progress and publication waits ([#247](https://github.com/rknightion/airsweeper/issues/247)) ([ec17d4e](https://github.com/rknightion/airsweeper/commit/ec17d4e8bb82ee83787971357fe7d91981e153f0))
* show shared publication backlog and offer a refresh ([#287](https://github.com/rknightion/airsweeper/issues/287)) ([ae742c7](https://github.com/rknightion/airsweeper/commit/ae742c7946cf02936a0e2ae8b91fdc55230fa34d))


### Bug Fixes

* bound signal sample downloads and let the listener pick the interval ([#283](https://github.com/rknightion/airsweeper/issues/283)) ([642f890](https://github.com/rknightion/airsweeper/commit/642f890cfbe2ca834f1fb03660380862b7ee3a03))
* classify empty audio consistently during transcription ([#231](https://github.com/rknightion/airsweeper/issues/231)) ([ed94d52](https://github.com/rknightion/airsweeper/commit/ed94d52f1885714c7ad18e53c522cb2cfd3cc46f))
* count checked sensor reports once across overlapping cuts ([#274](https://github.com/rknightion/airsweeper/issues/274)) ([da0e79a](https://github.com/rknightion/airsweeper/commit/da0e79aa7a9f1faf56189f3d1f3faee3b74bacb4))
* defer Spectrum refresh during keyboard and pointer use ([#268](https://github.com/rknightion/airsweeper/issues/268)) ([4736782](https://github.com/rknightion/airsweeper/commit/4736782d73242f632ccfa5b631ccc60bba0d99db))
* give weak utility meters a second pass after an empty reading ([#266](https://github.com/rknightion/airsweeper/issues/266)) ([56744f2](https://github.com/rknightion/airsweeper/commit/56744f227d4630d4c48b548a9796070ddba8d533))
* **harvest:** retry a hung SatDump once and name a failed reference check ([#172](https://github.com/rknightion/airsweeper/issues/172)) ([ad5f1d9](https://github.com/rknightion/airsweeper/commit/ad5f1d994ed6b23c2ccc0867a6ad09da2813f0d0))
* identify receiver mirrors even when the copy decodes ([#252](https://github.com/rknightion/airsweeper/issues/252)) ([e36c785](https://github.com/rknightion/airsweeper/commit/e36c7859ece71fcf58c21262e16157fa42890aa9))
* ignore missing slice data before ranking replay sources ([#275](https://github.com/rknightion/airsweeper/issues/275)) ([62671fa](https://github.com/rknightion/airsweeper/commit/62671faa443277eb092cf43489e192ef775f0405))
* keep a visible reception when the preferred copy is hidden ([#261](https://github.com/rknightion/airsweeper/issues/261)) ([df3353c](https://github.com/rknightion/airsweeper/commit/df3353c0ac37106b88a05a6d5ebffae1acf1433e))
* keep DMR packet bodies across adjacent harvest cuts ([#245](https://github.com/rknightion/airsweeper/issues/245)) ([d7f1fe0](https://github.com/rknightion/airsweeper/commit/d7f1fe0d1695bd6e377e89b6acdf82acefed5e24))
* keep recordings with at most a thousandth of samples lost ([#227](https://github.com/rknightion/airsweeper/issues/227)) ([852a2e7](https://github.com/rknightion/airsweeper/commit/852a2e796d6a9ecfd3c07424aa495cd815407ea0))
* keep shared listening copies outside accepted results ([#282](https://github.com/rknightion/airsweeper/issues/282)) ([baed8dc](https://github.com/rknightion/airsweeper/commit/baed8dcffc9d0f2d60b2ad0cd3fbe9b3002e5e29))
* keep the tuning grid stable across faster FFT block lengths ([#285](https://github.com/rknightion/airsweeper/issues/285)) ([7496b0f](https://github.com/rknightion/airsweeper/commit/7496b0f6e8538a808221e0ad38c61507fd27024d))
* keep untimed encryption metadata separate from calls ([#218](https://github.com/rknightion/airsweeper/issues/218)) ([1f49d5d](https://github.com/rknightion/airsweeper/commit/1f49d5dc9abdcb6a62b8fe586eca89a2f4a6342d))
* label gallery measurements, playback and theme state ([#235](https://github.com/rknightion/airsweeper/issues/235)) ([6100edc](https://github.com/rknightion/airsweeper/commit/6100edc00e2610eda3bfee9144002aa4b7cea54f))
* load all stored text for visible signal observations ([#233](https://github.com/rknightion/airsweeper/issues/233)) ([fb2d85e](https://github.com/rknightion/airsweeper/commit/fb2d85eb1d44f78d6ee898d9b4878b80ade07d61))
* name page views and move focus only on navigation ([#260](https://github.com/rknightion/airsweeper/issues/260)) ([19d436a](https://github.com/rknightion/airsweeper/commit/19d436a16da0198e7fa07798298923d6cd7c1375))
* open recordings outside the list and link observations ([#278](https://github.com/rknightion/airsweeper/issues/278)) ([6ae0dc2](https://github.com/rknightion/airsweeper/commit/6ae0dc2999c2e70b1f286f64831948f3a89a4417))
* page past the signal limit and handle empty spectrum ranges ([#288](https://github.com/rknightion/airsweeper/issues/288)) ([6b7d243](https://github.com/rknightion/airsweeper/commit/6b7d243bda9954a7b0169bef9b51bac2d57734e0))
* preserve checked P25 call boundaries across probes ([#236](https://github.com/rknightion/airsweeper/issues/236)) ([50b24f6](https://github.com/rknightion/airsweeper/commit/50b24f68611144efab311568eff938b9ffebf7af))
* preserve the required channel rate during replay ([#221](https://github.com/rknightion/airsweeper/issues/221)) ([f6b109c](https://github.com/rknightion/airsweeper/commit/f6b109c8d0e95861934e2a280e3e2ce75a4d4c16))
* recognise fast hopping cycles without naming short repeaters ([#263](https://github.com/rknightion/airsweeper/issues/263)) ([c977081](https://github.com/rknightion/airsweeper/commit/c97708196c26cc799612a8bb1a4a08445b531cec))
* refresh shared transcripts by the winning call event key ([#277](https://github.com/rknightion/airsweeper/issues/277)) ([5d4affd](https://github.com/rknightion/airsweeper/commit/5d4affd1649264df37f03b9013ea3211c5959365))
* release file descriptors for spilled harvest windows ([#179](https://github.com/rknightion/airsweeper/issues/179)) ([660eeb6](https://github.com/rknightion/airsweeper/commit/660eeb69b9e2ec8568292286f05e1e90d4e9d55d))
* report failed page requests and ignore stale waterfalls ([#237](https://github.com/rknightion/airsweeper/issues/237)) ([8cc31bb](https://github.com/rknightion/airsweeper/commit/8cc31bbc36291b36b05a792d509d58f356ec16a7))
* report radio capture separately from processing ([#254](https://github.com/rknightion/airsweeper/issues/254)) ([cfeb46f](https://github.com/rknightion/airsweeper/commit/cfeb46f635920ac0b705396b0faef92a5eddf3ac))
* retain bounded packet context for LoRa and Sigfox harvests ([#269](https://github.com/rknightion/airsweeper/issues/269)) ([6497e18](https://github.com/rknightion/airsweeper/commit/6497e1860419ee4930ddc9d265bac7b2d6ec6a21))
* retry a pooled DMR timeout once in a fresh folder ([#240](https://github.com/rknightion/airsweeper/issues/240)) ([47ade46](https://github.com/rknightion/airsweeper/commit/47ade462be9039fd391c07651918e3187ffcebd4))
* retry a timed-out DMR decoder once ([#184](https://github.com/rknightion/airsweeper/issues/184)) ([e5dea0d](https://github.com/rknightion/airsweeper/commit/e5dea0da3a4674b9087a09df9e087d7d3d04daa9))
* share the standard PSK31 alphabet across reader and generator ([#222](https://github.com/rknightion/airsweeper/issues/222)) ([52e3a1b](https://github.com/rknightion/airsweeper/commit/52e3a1b79cb9585640b12a4bf5677d3529c487e8))
* show actionable cluster errors and command help ([#224](https://github.com/rknightion/airsweeper/issues/224)) ([198b810](https://github.com/rknightion/airsweeper/commit/198b810a1ade05e47cb3c3976cfffe1fe5083acf))
* show saved speaker labels for the selected reception ([#271](https://github.com/rknightion/airsweeper/issues/271)) ([7967439](https://github.com/rknightion/airsweeper/commit/79674393fbb539917a7c26b72dfcffb26de5dff4))
* show the active signal sort direction and remove inert buttons ([#272](https://github.com/rknightion/airsweeper/issues/272)) ([d563d5b](https://github.com/rknightion/airsweeper/commit/d563d5beb43c61f7fea9615d435697990e580440))
* show why a conversation matched beyond the message limit ([#289](https://github.com/rknightion/airsweeper/issues/289)) ([9b54a7d](https://github.com/rknightion/airsweeper/commit/9b54a7db0908fc49d59ea012fe9684105b85a3e8))
* test naming floors against the chance of an unlucky run ([#220](https://github.com/rknightion/airsweeper/issues/220)) ([9738338](https://github.com/rknightion/airsweeper/commit/97383382c80eecd13ffed94b7d102d75c13ea8ef))
* track shared pulse and amateur reader dependencies ([#255](https://github.com/rknightion/airsweeper/issues/255)) ([1a18251](https://github.com/rknightion/airsweeper/commit/1a1825125ed3c70debfe2f72c8ae52dd2873435b))


### Performance Improvements

* batch shared conversation writes in the existing transaction ([#241](https://github.com/rknightion/airsweeper/issues/241)) ([01a2514](https://github.com/rknightion/airsweeper/commit/01a2514e15aebab01849d11b403661b15476fb00))
* choose FFT-friendly channel block lengths ([#250](https://github.com/rknightion/airsweeper/issues/250)) ([4af720e](https://github.com/rknightion/airsweeper/commit/4af720e2e125ed0878ded07cd4e0ee7d31d0b4cf))
* gather OFDM prefix rows without a full index matrix ([#251](https://github.com/rknightion/airsweeper/issues/251)) ([932e5ef](https://github.com/rknightion/airsweeper/commit/932e5ef88c13ba7535e1a9d5df850eebafd38096))
* hash shared packet samples once per checkpoint ([#230](https://github.com/rknightion/airsweeper/issues/230)) ([230f1a0](https://github.com/rknightion/airsweeper/commit/230f1a092cb1a18a6e0ed1feeab669a2b0cdc538))
* index position resets, message links and call copies ([#219](https://github.com/rknightion/airsweeper/issues/219)) ([9628dcf](https://github.com/rknightion/airsweeper/commit/9628dcf9a6c3ce974f7804c80d8640a2f077f774))
* measure busy slices and share repeated channel work ([#276](https://github.com/rknightion/airsweeper/issues/276)) ([f3e08b1](https://github.com/rknightion/airsweeper/commit/f3e08b1dd537aa595384aeb76969d60589e65f75))
* read SQLite transcripts only for the requested calls ([#249](https://github.com/rknightion/airsweeper/issues/249)) ([6eb1f63](https://github.com/rknightion/airsweeper/commit/6eb1f63c5762fc01060cf910c99fb4afba0210d0))
* rebuild catalogue signals on the analyser schedule ([#256](https://github.com/rknightion/airsweeper/issues/256)) ([87c78d9](https://github.com/rknightion/airsweeper/commit/87c78d9944bb8454dad220de9b6d5d967c0d8438))
* resample both sensor channels with one real filter ([#228](https://github.com/rknightion/airsweeper/issues/228)) ([048d466](https://github.com/rknightion/airsweeper/commit/048d46623f5960c8b92929f52f2c7cad703bd9c0))
* share unindexed decompression across ordered replay cuts ([#253](https://github.com/rknightion/airsweeper/issues/253)) ([bda757e](https://github.com/rknightion/airsweeper/commit/bda757ed6f256a61b51e26642114f8dfd427d3b4))
* skip measurements for fully covered harvest bursts ([#286](https://github.com/rknightion/airsweeper/issues/286)) ([9624c0c](https://github.com/rknightion/airsweeper/commit/9624c0cc450235325780f0cf3d6d58c080afef64))
* skip the waterfall when reading quiet slices ([#223](https://github.com/rknightion/airsweeper/issues/223)) ([98dec77](https://github.com/rknightion/airsweeper/commit/98dec771ec8eafe92a02530f2f396567babf2d49))


### Documentation

* define the checks and review rules for maintainer runs ([#215](https://github.com/rknightion/airsweeper/issues/215)) ([2d78f5d](https://github.com/rknightion/airsweeper/commit/2d78f5d54f9c0d2fa15631b587a70567c6efe7d8))
* explain the measured limit on generic on-off keying ([#270](https://github.com/rknightion/airsweeper/issues/270)) ([f2e1652](https://github.com/rknightion/airsweeper/commit/f2e16523313e24c71e4c31559a9013853646d795))
* explain why a sweep leaves each remaining type unnamed ([#246](https://github.com/rknightion/airsweeper/issues/246)) ([e034bae](https://github.com/rknightion/airsweeper/commit/e034baeb40cdcebf2ec29309a478794e648c7c27))
* refresh documentation for changes since 282ad75bab4f ([#258](https://github.com/rknightion/airsweeper/issues/258)) ([55bdfcd](https://github.com/rknightion/airsweeper/commit/55bdfcdb595635dc53462a6b185a210fdb66ce34))
* refresh documentation for changes since 55bdfcdb5956 ([#279](https://github.com/rknightion/airsweeper/issues/279)) ([fe8dc5d](https://github.com/rknightion/airsweeper/commit/fe8dc5da1423d855ac25c2932a1c87dad242e0a1))
* refresh documentation for changes since be0117ce89a6 ([#186](https://github.com/rknightion/airsweeper/issues/186)) ([282ad75](https://github.com/rknightion/airsweeper/commit/282ad75bab4f5bc8525a99d6557278c560b923b5))
* refresh documentation for changes since fe8dc5da1423 ([#290](https://github.com/rknightion/airsweeper/issues/290)) ([e075c8f](https://github.com/rknightion/airsweeper/commit/e075c8fd7b3919e092899632eba00deae332c7e7))
* refresh documentation for changes since v0.3.1 ([#130](https://github.com/rknightion/airsweeper/issues/130)) ([be0117c](https://github.com/rknightion/airsweeper/commit/be0117ce89a6ffe52e6ff83b64d1181f1a4dc914))
* save the country pack before starting the container ([#229](https://github.com/rknightion/airsweeper/issues/229)) ([920e396](https://github.com/rknightion/airsweeper/commit/920e39672e877e6ca4efbe89b67618fb1880b01e))

## [0.4.0](https://github.com/rknightion/airsweeper/compare/v0.3.1...v0.4.0) (2026-12-24)


### Features

* add an optional cleaned listening copy of analogue calls ([#123](https://github.com/rknightion/airsweeper/issues/123)) ([664d2e9](https://github.com/rknightion/airsweeper/commit/664d2e99336ac1098cee799da381efc14aa5efad))
* admit harvest work by memory and change the worker count on resume ([#165](https://github.com/rknightion/airsweeper/issues/165)) ([d7bc3dd](https://github.com/rknightion/airsweeper/commit/d7bc3ddf0b243a750e03300e9c0cf67eb3e08298))
* backfill harvested results with new readers ([#88](https://github.com/rknightion/airsweeper/issues/88)) ([f3c523b](https://github.com/rknightion/airsweeper/commit/f3c523bc744d3b1386556d6cfe9d6ee0c1279de3))
* check full signal widths when planning slices ([#86](https://github.com/rknightion/airsweeper/issues/86)) ([92ef7d4](https://github.com/rknightion/airsweeper/commit/92ef7d4a8b01618f814bc29d663a4bc6a9aecc67))
* check harvest builds and keep reader context across windows ([#97](https://github.com/rknightion/airsweeper/issues/97)) ([d75cc9a](https://github.com/rknightion/airsweeper/commit/d75cc9af89d4df15c26476a1d14a6575e7397c48))
* check IL2P and FX.25 packet frames ([#69](https://github.com/rknightion/airsweeper/issues/69)) ([e816681](https://github.com/rknightion/airsweeper/commit/e81668184a08052f3f95ff4d394f369bee5d023f))
* check paired telemetry, fast packet radio and mode N format B ([#58](https://github.com/rknightion/airsweeper/issues/58)) ([0fc8ddd](https://github.com/rknightion/airsweeper/commit/0fc8ddd758641f15b4b890b4478d2dc8b9b3557a))
* check paired-tone packets and SUN-FSK physical frames ([#56](https://github.com/rknightion/airsweeper/issues/56)) ([f89d679](https://github.com/rknightion/airsweeper/commit/f89d67986e64caee741b73c5b85ddfab8094036c))
* check weak radio headers and traffic signalling ([#64](https://github.com/rknightion/airsweeper/issues/64)) ([3d73067](https://github.com/rknightion/airsweeper/commit/3d73067389e91b413d9e3a669f7e553032270c90))
* checkpoint decoder batches, split adjacent calls and report harvest progress ([#122](https://github.com/rknightion/airsweeper/issues/122)) ([8fff1b3](https://github.com/rknightion/airsweeper/commit/8fff1b3ccc87337d22386f91b81d0f22717b6cf7))
* count repeated navigation identifications ([#71](https://github.com/rknightion/airsweeper/issues/71)) ([68a1cb7](https://github.com/rknightion/airsweeper/commit/68a1cb70df7e8148655c9e89af70b70a2987c936))
* decode and store voice and data from recordings ([#91](https://github.com/rknightion/airsweeper/issues/91)) ([25a2987](https://github.com/rknightion/airsweeper/commit/25a298700ecd0646a3759011b06b74ba2fcf2d68))
* export digital voice calls and checked positions from recordings ([#55](https://github.com/rknightion/airsweeper/issues/55)) ([43bc971](https://github.com/rknightion/airsweeper/commit/43bc97102440b22fa48fe568eb18ae21c53ecc5c))
* follow predicted satellite tracks in the harvest and read Iridium time signals ([#126](https://github.com/rknightion/airsweeper/issues/126)) ([638260f](https://github.com/rknightion/airsweeper/commit/638260fab2a8ddf4da62e39eb72a50b945a6e58b))
* group recovered calls into conversations ([#94](https://github.com/rknightion/airsweeper/issues/94)) ([e2aa2bb](https://github.com/rknightion/airsweeper/commit/e2aa2bb7e114124e8190a38d6824125b3d77e919))
* harvest messages and calls from many recordings ([#87](https://github.com/rknightion/airsweeper/issues/87)) ([e6c8ede](https://github.com/rknightion/airsweeper/commit/e6c8ede524caf4f2a29a179338f4af86ca7fb354))
* keep a private signal collection that grows over time ([#118](https://github.com/rknightion/airsweeper/issues/118)) ([ecf312a](https://github.com/rknightion/airsweeper/commit/ecf312a1906347c813adf332a803352ada5df835))
* keep the raw voice frames of digital calls ([#124](https://github.com/rknightion/airsweeper/issues/124)) ([6ea9cbc](https://github.com/rknightion/airsweeper/commit/6ea9cbcc574b35ef9d94885dab0704d0fdfe1807))
* look for unclassified bursts during the harvest ([#116](https://github.com/rknightion/airsweeper/issues/116)) ([b056489](https://github.com/rknightion/airsweeper/commit/b056489f3d318edfa77deaee3b9aa3cb66fd96c8))
* make voice frames audible with mbelib-neo by default ([#121](https://github.com/rknightion/airsweeper/issues/121)) ([d74b09d](https://github.com/rknightion/airsweeper/commit/d74b09dcbf4fa31c10fe6091288eea8ea83260fc))
* measure four repeated burst formats ([#70](https://github.com/rknightion/airsweeper/issues/70)) ([d4f5b75](https://github.com/rknightion/airsweeper/commit/d4f5b75a82337d3b0bd71bc158c38c71f8154af6))
* measure repeated cells and two short radio frame formats ([#59](https://github.com/rknightion/airsweeper/issues/59)) ([5559b46](https://github.com/rknightion/airsweeper/commit/5559b46464fecd391d6e8c5d2cc112a0f70bc6c4))
* measure repeated headers on fast FSK bursts ([#73](https://github.com/rknightion/airsweeper/issues/73)) ([7936ab1](https://github.com/rknightion/airsweeper/commit/7936ab15aa472dbcdb658945455bbe7c7a5576ce))
* measure short FM pulses with a 32 kHz alternating lead ([#76](https://github.com/rknightion/airsweeper/issues/76)) ([fbbdace](https://github.com/rknightion/airsweeper/commit/fbbdacee09ed6d581dfc0da29463e2f3ae64fd57))
* place messages at their own time and check LoRa bodies ([#92](https://github.com/rknightion/airsweeper/issues/92)) ([aaacce6](https://github.com/rknightion/airsweeper/commit/aaacce66ae5b5733ec2dbeb0dcf0ec4f726780be))
* read amateur modes from recordings ([#96](https://github.com/rknightion/airsweeper/issues/96)) ([3787bd7](https://github.com/rknightion/airsweeper/commit/3787bd7905da8bdef913c56ddbe3d20a0efb87dc))
* read LJ1200 tracking frames ([#106](https://github.com/rknightion/airsweeper/issues/106)) ([9a755fd](https://github.com/rknightion/airsweeper/commit/9a755fddaea07cbc4d2281c6eb5a05f8e1ab7222))
* read more TETRA, Fusion and P25 data ([#115](https://github.com/rknightion/airsweeper/issues/115)) ([652fe8b](https://github.com/rknightion/airsweeper/commit/652fe8b43484d0378da49d9adf4201ed95dd4624))
* read RDS from short FM recordings ([#90](https://github.com/rknightion/airsweeper/issues/90)) ([da86e01](https://github.com/rknightion/airsweeper/commit/da86e0117decb40c1b0398f872185d1d7ea75cfa))
* read Sigfox uplink frames ([#103](https://github.com/rknightion/airsweeper/issues/103)) ([7817a09](https://github.com/rknightion/airsweeper/commit/7817a098825ef3f6da80263ea998ddf781367244))
* read small satellite and distress beacon data ([#125](https://github.com/rknightion/airsweeper/issues/125)) ([7734f8c](https://github.com/rknightion/airsweeper/commit/7734f8c93ac9317d48ac48ef76fc2f00a9ecbace))
* read SUN, LoRaWAN, EnOcean and KNX frames ([#100](https://github.com/rknightion/airsweeper/issues/100)) ([202fabf](https://github.com/rknightion/airsweeper/commit/202fabfecfb9d05316bbeddcedbc96cc4a9d483d))
* read the second LJ1200 row layout ([#111](https://github.com/rknightion/airsweeper/issues/111)) ([7d143f1](https://github.com/rknightion/airsweeper/commit/7d143f1492d52aed170eed2eaa20e779a0c712f6))
* record the polarity of DCS codes on analogue calls ([#93](https://github.com/rknightion/airsweeper/issues/93)) ([65fc1d2](https://github.com/rknightion/airsweeper/commit/65fc1d2de8bf7f750947b9fe68a21fa5fde420ec))
* report live reader, queue and conversation state ([#104](https://github.com/rknightion/airsweeper/issues/104)) ([f54635e](https://github.com/rknightion/airsweeper/commit/f54635e9cabcb24f1b558020ea5404c9f3d2bc27))
* report reader versions and results in job telemetry ([#82](https://github.com/rknightion/airsweeper/issues/82)) ([0475696](https://github.com/rknightion/airsweeper/commit/0475696c940a68928a3b6ec5c418aaea258f0942))
* report transcription progress and queue age ([#112](https://github.com/rknightion/airsweeper/issues/112)) ([c326e6f](https://github.com/rknightion/airsweeper/commit/c326e6f44255b95512874a69f5b3d55e0049f57d))
* reuse ready decoder processes during offline voice export ([#66](https://github.com/rknightion/airsweeper/issues/66)) ([74508e8](https://github.com/rknightion/airsweeper/commit/74508e8890cfeb3323dddcc93a8ac44681a3d381))
* save checked DMR data beside voice calls ([#99](https://github.com/rknightion/airsweeper/issues/99)) ([1f770b1](https://github.com/rknightion/airsweeper/commit/1f770b118b8bb30e97c5371bf156e630f0205dd4))
* search and play conversations ([#98](https://github.com/rknightion/airsweeper/issues/98)) ([5205d25](https://github.com/rknightion/airsweeper/commit/5205d2570d23d9a8798023b7bbe16092342d861f))
* share one busy recording between several harvest workers ([#163](https://github.com/rknightion/airsweeper/issues/163)) ([cd20c18](https://github.com/rknightion/airsweeper/commit/cd20c185af06f40affe135f92be84372790699d2))
* store DMR system data and the encryption state of calls ([#108](https://github.com/rknightion/airsweeper/issues/108)) ([01233e3](https://github.com/rknightion/airsweeper/commit/01233e3d59e8168f1452c55864c6b4ca9e83f3d7))
* trace commands and recording workers with opt-in telemetry ([#74](https://github.com/rknightion/airsweeper/issues/74)) ([ba16da0](https://github.com/rknightion/airsweeper/commit/ba16da0962ebdcf425c27c89705909353e8e8c1f))
* trace radio jobs across workers with the optional OpenTelemetry SDK ([#61](https://github.com/rknightion/airsweeper/issues/61)) ([5a3b150](https://github.com/rknightion/airsweeper/commit/5a3b15073702dde913dcbdaa980523bdf61bbcf4))
* transcribe clear calls automatically and keep every model version ([#117](https://github.com/rknightion/airsweeper/issues/117)) ([c8177d4](https://github.com/rknightion/airsweeper/commit/c8177d4726677daa9ba25fde0de6b1f331a5b686))
* transcribe clear calls with local speech models ([#102](https://github.com/rknightion/airsweeper/issues/102)) ([abcff7b](https://github.com/rknightion/airsweeper/commit/abcff7b1c964172a6a95998b50fc29796ddea9b3))
* upgrade a stopped harvest to a newer version on request ([#167](https://github.com/rknightion/airsweeper/issues/167)) ([43c627f](https://github.com/rknightion/airsweeper/commit/43c627fae64b1853fcda096e0bb6cbdf0e5e1bb4))


### Bug Fixes

* ask for corroboration where a sensor check is weak ([#119](https://github.com/rknightion/airsweeper/issues/119)) ([df0e98f](https://github.com/rknightion/airsweeper/commit/df0e98f71d203c9a48488b64dc8b443fe6597a82))
* continue listen exports after unreadable recordings ([#63](https://github.com/rknightion/airsweeper/issues/63)) ([e770d10](https://github.com/rknightion/airsweeper/commit/e770d103045df5116da69023ffcf95eb20890593))
* find meter frames wherever a window starts ([#95](https://github.com/rknightion/airsweeper/issues/95)) ([0c772de](https://github.com/rknightion/airsweeper/commit/0c772dee8e3833cafcb8c8c98fc96835c2dac08b))
* find sensor frames beside a stronger burst ([#113](https://github.com/rknightion/airsweeper/issues/113)) ([ba9ab33](https://github.com/rknightion/airsweeper/commit/ba9ab3325669ea7bb71aefbdf04cfdab281bd191))
* find the centre of a narrow voice signal before reading it ([#129](https://github.com/rknightion/airsweeper/issues/129)) ([12d3eff](https://github.com/rknightion/airsweeper/commit/12d3eff082985637458b50735b2ebf89a4e0b3da))
* give packets the same result in every window ([#109](https://github.com/rknightion/airsweeper/issues/109)) ([c86648a](https://github.com/rknightion/airsweeper/commit/c86648a7c422151708d6d250d1ece082e9e68a91))
* keep dPMR channel checks inside the transmission ([#65](https://github.com/rknightion/airsweeper/issues/65)) ([c6135d2](https://github.com/rknightion/airsweeper/commit/c6135d27728f3a68917bf08a6227f68ccdb83c61))
* keep every audio piece of a Fusion transmission ([#114](https://github.com/rknightion/airsweeper/issues/114)) ([1cc9a52](https://github.com/rknightion/airsweeper/commit/1cc9a525d0e2c2abd07974caa8c91b892b28ff1a))
* keep packets and DMR privacy correct across harvest windows ([#101](https://github.com/rknightion/airsweeper/issues/101)) ([dd0534f](https://github.com/rknightion/airsweeper/commit/dd0534f3ff71a118f8fee814b329bf8351469e6c))
* keep unknown bursts that no decoded message covers ([#164](https://github.com/rknightion/airsweeper/issues/164)) ([b989e40](https://github.com/rknightion/airsweeper/commit/b989e40c6e8d55b136a97da1fa08e4411c4858cf))
* leave out harvest audio only for calls signalled as encrypted ([#120](https://github.com/rknightion/airsweeper/issues/120)) ([218bcf2](https://github.com/rknightion/airsweeper/commit/218bcf2efeefcc1ed34fd2fb7dbedbad01a0ae17))
* name the processing phase clearly ([#67](https://github.com/rknightion/airsweeper/issues/67)) ([b4d2287](https://github.com/rknightion/airsweeper/commit/b4d2287a7e793e3dec3d2397b4803b3010dba6fd))
* read DSC and iMet-4 frames in wide noise ([#110](https://github.com/rknightion/airsweeper/issues/110)) ([c331c52](https://github.com/rknightion/airsweeper/commit/c331c52fa0079b910c69b25b6929c013ef2fe058))
* read packet radio frames in wide noise ([#107](https://github.com/rknightion/airsweeper/issues/107)) ([b2fc832](https://github.com/rknightion/airsweeper/commit/b2fc8328246c3d2b1ec460bb20fdfd7ab9a2ecc2))
* recover short sensor messages, and skip quiet windows when asked ([#166](https://github.com/rknightion/airsweeper/issues/166)) ([98e0e55](https://github.com/rknightion/airsweeper/commit/98e0e55c906590226faf696a6877316bc98853ae))
* recover weak Z-Wave R2 frames and reject neighbouring channels ([#72](https://github.com/rknightion/airsweeper/issues/72)) ([d04db86](https://github.com/rknightion/airsweeper/commit/d04db86742710a5589b220d008f368488f60ef4e))
* retry a stalled harvest recording instead of waiting for ever ([#105](https://github.com/rknightion/airsweeper/issues/105)) ([b48127a](https://github.com/rknightion/airsweeper/commit/b48127aadfff5c87c0b7976d22cdc5960059683e))


### Documentation

* add a Grafana dashboard for airsweeper jobs ([#68](https://github.com/rknightion/airsweeper/issues/68)) ([0763272](https://github.com/rknightion/airsweeper/commit/0763272217744f6ba20a7d19964a92be4a643df5))
* show the web page in pictures ([#128](https://github.com/rknightion/airsweeper/issues/128)) ([000a174](https://github.com/rknightion/airsweeper/commit/000a1746f36d6f3a45bc205c5d8652badd6f5dce))

## [0.3.1](https://github.com/rknightion/airsweeper/compare/v0.3.0...v0.3.1) (2026-12-24)


### Bug Fixes

* read tyre sensors and meter packets with a short lead-in ([#50](https://github.com/rknightion/airsweeper/issues/50)) ([b5ae39c](https://github.com/rknightion/airsweeper/commit/b5ae39cbedf8ce4485d48d285bcd4d9351a3a60f))
* retain weaker symbols in continuous pager transmissions ([#52](https://github.com/rknightion/airsweeper/issues/52)) ([8317746](https://github.com/rknightion/airsweeper/commit/8317746069c13790175045c464af0b50706119c1))

## [0.3.0](https://github.com/rknightion/airsweeper/compare/v0.2.0...v0.3.0) (2026-12-24)


### Features

* decode 868 MHz hopping packets, E9CA, V.23 and narrow EN 13757 data ([#46](https://github.com/rknightion/airsweeper/issues/46)) ([807712e](https://github.com/rknightion/airsweeper/commit/807712e4596b96e1a2446110f1d0a85b46469d27))
* decode heating, tyre and telemetry packets and idle Ethernet ([#43](https://github.com/rknightion/airsweeper/issues/43)) ([146fddd](https://github.com/rknightion/airsweeper/commit/146fddd3720fa713e7733b5bbf28decea03cb2cb))
* recognise narrow telemetry and local interference ([#47](https://github.com/rknightion/airsweeper/issues/47)) ([44262f3](https://github.com/rknightion/airsweeper/commit/44262f32515b7d80a6ca6426f9cc3a168a9e85e4))


### Bug Fixes

* keep hopping packets with long steady tones ([#49](https://github.com/rknightion/airsweeper/issues/49)) ([feb485f](https://github.com/rknightion/airsweeper/commit/feb485f2d6c981ab1664fd40d2e4f70ec1763f31))
* stop calling pulsed interference narrow FM speech ([#48](https://github.com/rknightion/airsweeper/issues/48)) ([698835b](https://github.com/rknightion/airsweeper/commit/698835bc342a4356a1e9dcca7121117d3efdddc5))

## [0.2.0](https://github.com/rknightion/airsweeper/compare/v0.1.0...v0.2.0) (2026-12-23)


### Features

* decode Delta Dore X3D home control ([#38](https://github.com/rknightion/airsweeper/issues/38)) ([38de18f](https://github.com/rknightion/airsweeper/commit/38de18f067da5dc24fb31e94104387af90bde78a))
* find frequency hoppers and bursts that repeat at a fixed interval ([#36](https://github.com/rknightion/airsweeper/issues/36)) ([cd33c62](https://github.com/rknightion/airsweeper/commit/cd33c628574f45b6e7ab98aa8b1b567acd0ec78b))
* find short and weak signals, and keep signals apart on a sloping floor ([#28](https://github.com/rknightion/airsweeper/issues/28)) ([a020ef8](https://github.com/rknightion/airsweeper/commit/a020ef80e82812d95dbc4d6a25755c4b7f96bace))
* name MeshCore and LoRaWAN by their settings, and LoRa with short chirps ([#40](https://github.com/rknightion/airsweeper/issues/40)) ([acfdd4b](https://github.com/rknightion/airsweeper/commit/acfdd4bff34cc4ef3487030f1ab0f0e00aa10949))
* name the sub-GHz Zigbee radio of smart meters ([#39](https://github.com/rknightion/airsweeper/issues/39)) ([5fe253f](https://github.com/rknightion/airsweeper/commit/5fe253f214ea27331f4fecab746db788ab98ba85))
* say what a quiet slice could have hidden, and mark signals made in the receiver ([#42](https://github.com/rknightion/airsweeper/issues/42)) ([f5a80aa](https://github.com/rknightion/airsweeper/commit/f5a80aae25e5fc50cdaea601b749384baf91a9c8))
* show how each signal was found and named ([#41](https://github.com/rknightion/airsweeper/issues/41)) ([2a725a5](https://github.com/rknightion/airsweeper/commit/2a725a58a53175b048d6d00e695206859abbe4e3))


### Bug Fixes

* **record:** report lost samples and their places ([#33](https://github.com/rknightion/airsweeper/issues/33)) ([e9e547e](https://github.com/rknightion/airsweeper/commit/e9e547e16357d23d37e2c98495789d2ee4342def))

## 0.1.0 (2026-12-23)


### Features

* record a sweep, name every signal and show it on a page ([#1](https://github.com/rknightion/airsweeper/issues/1)) ([febf35e](https://github.com/rknightion/airsweeper/commit/febf35e5956158310244262e508bbcd54eb7ad42))


### Bug Fixes

* keep a cut inside what was sampled, and try the lowest gain too ([#3](https://github.com/rknightion/airsweeper/issues/3)) ([598cdb0](https://github.com/rknightion/airsweeper/commit/598cdb040ea89aeddba1259d1aad84582a6c493c))


### Documentation

* record the approved architecture ([b002cc6](https://github.com/rknightion/airsweeper/commit/b002cc617cdd0ba9d37576dafbee56346839f528))
