# Changelog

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
