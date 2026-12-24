# Changelog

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
