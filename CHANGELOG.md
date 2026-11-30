# Changelog

## [0.5.0](https://github.com/MementoRC/hb-strategy-framework/compare/v0.4.0...v0.5.0) (2026-11-30)


### ⚠ BREAKING CHANGES

* **linked_orders:** constructing the manager without an allocator and with a volatile or non-HWM store now raises instead of warning.
* **linked_orders:** LinkedCancelOutcome is no longer a dataclass (dataclasses.replace/asdict no longer work; construct it with keyword arguments). CancelOutcome is a different class; identity checks against the old SF enum class fail.

### Features

* **linked_orders:** adopt dtp v0.12.0 CancelOutcome / LinkedCancelOutcome ([#84](https://github.com/MementoRC/hb-strategy-framework/issues/84)) ([9912a1a](https://github.com/MementoRC/hb-strategy-framework/commit/9912a1aad68fc3db9e65c695ffc60c38f546a057)), closes [#83](https://github.com/MementoRC/hb-strategy-framework/issues/83)
* **linked_orders:** opt-in emulated OCO/BRACKET manager (P8) ([#82](https://github.com/MementoRC/hb-strategy-framework/issues/82)) ([6b33e99](https://github.com/MementoRC/hb-strategy-framework/commit/6b33e9960806ad7a6b54c7041bb8429086987ed9))
* **linked_orders:** pluggable atomic GroupIdAllocator ([#98](https://github.com/MementoRC/hb-strategy-framework/issues/98)) ([#99](https://github.com/MementoRC/hb-strategy-framework/issues/99)) ([539a3a6](https://github.com/MementoRC/hb-strategy-framework/commit/539a3a6fc88aea1b5ad7bf5fbeab0e4734bc55ac))
* **linked_orders:** versioned JSON codec for GroupRecord ([#111](https://github.com/MementoRC/hb-strategy-framework/issues/111)) ([#112](https://github.com/MementoRC/hb-strategy-framework/issues/112)) ([461cc11](https://github.com/MementoRC/hb-strategy-framework/commit/461cc11c31ae2583cd76207e4e14bf8e86efac71))


### Bug Fixes

* **linked_orders:** back off get_leg retries for unresolved legs ([#95](https://github.com/MementoRC/hb-strategy-framework/issues/95)) ([#97](https://github.com/MementoRC/hb-strategy-framework/issues/97)) ([f104310](https://github.com/MementoRC/hb-strategy-framework/commit/f10431080ae37468618c48190671be12b75ed531))
* **linked_orders:** bound-aware group ids, never persist a rejected id ([#90](https://github.com/MementoRC/hb-strategy-framework/issues/90)) ([#91](https://github.com/MementoRC/hb-strategy-framework/issues/91)) ([6785e27](https://github.com/MementoRC/hb-strategy-framework/commit/6785e279c4a33681562a3a6895df9c69ab5d8d0d))
* **linked_orders:** fail closed on volatile group ids ([#108](https://github.com/MementoRC/hb-strategy-framework/issues/108)) ([#116](https://github.com/MementoRC/hb-strategy-framework/issues/116)) ([4ac7ff4](https://github.com/MementoRC/hb-strategy-framework/commit/4ac7ff4461727aaa2ade4f1d2b92aa707b8c8c3a))
* **linked_orders:** group ids never repeat across restarts ([#89](https://github.com/MementoRC/hb-strategy-framework/issues/89)) ([604ee46](https://github.com/MementoRC/hb-strategy-framework/commit/604ee46b59124812ddd11445df57f344004c7fb6)), closes [#88](https://github.com/MementoRC/hb-strategy-framework/issues/88)
* **linked_orders:** hold understated FILLED reports; accept after N stable confirmations ([#105](https://github.com/MementoRC/hb-strategy-framework/issues/105)) ([#106](https://github.com/MementoRC/hb-strategy-framework/issues/106)) ([d853115](https://github.com/MementoRC/hb-strategy-framework/commit/d8531152d2e054a5a44db7644465d64037f81ff3))
* **linked_orders:** key recover, lost-reply and orphan cancel on link_tag ([#110](https://github.com/MementoRC/hb-strategy-framework/issues/110)) ([#113](https://github.com/MementoRC/hb-strategy-framework/issues/113)) ([b5ad9f7](https://github.com/MementoRC/hb-strategy-framework/commit/b5ad9f78a84dbd2ba63384d2c0aaa96582273c01))
* **linked_orders:** reject allocator ids held by live orphans; document multi-host caveats ([#100](https://github.com/MementoRC/hb-strategy-framework/issues/100)) ([20cf2e2](https://github.com/MementoRC/hb-strategy-framework/commit/20cf2e2a3b3d3895204ab7d0218cca56588d01f6))
* **linked_orders:** signed net residual_filled + dtp v0.13.0 cancel status ([#86](https://github.com/MementoRC/hb-strategy-framework/issues/86)) ([9679d09](https://github.com/MementoRC/hb-strategy-framework/commit/9679d095caf3ad9968cd8e76d61afdcbcaf99acf)), closes [#85](https://github.com/MementoRC/hb-strategy-framework/issues/85)
* **linked_orders:** warn when group ids are volatile ([#108](https://github.com/MementoRC/hb-strategy-framework/issues/108)) ([#109](https://github.com/MementoRC/hb-strategy-framework/issues/109)) ([e57b3eb](https://github.com/MementoRC/hb-strategy-framework/commit/e57b3eb343a27edee488789d3a19403b4b906e08))
