# Changelog

## [2.3.0](https://github.com/cardano-foundation/catalyst-tx-verifier/compare/v2.2.3...v2.3.0) (2026-12-23)


### Features

* accept plain http for a Kubernetes service in the same cluster ([f2a2fa8](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/f2a2fa837ef677ed27a4c006a305f14d8eb567d6))
* accept plain http for a Kubernetes service in the same cluster ([2487f5e](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/2487f5e3917a06d7c08483d618ea8556fa9cc412))


### Bug Fixes

* publish only a release's own commit, and only over a tag GHCR says is missing ([592b502](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/592b502f98a79dfbb84924dec653ac7001702fe3))

## [2.2.3](https://github.com/cardano-foundation/catalyst-tx-verifier/compare/v2.2.2...v2.2.3) (2026-12-21)


### Bug Fixes

* check out with actions/checkout v7.0.1 in the publish workflow ([f0f8f59](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/f0f8f59e2e245aae2170844365d0eee7fd417ef7))
* check out with actions/checkout v7.0.1 in the publish workflow ([ccb7926](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/ccb7926cbb5330ad0c4d66e032a3ded95ec838a9))
* label the image with the public repository as its source ([a93f24f](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/a93f24fd8695d92a416ed61bde470ddf214cc8b3))
* label the image with the public repository as its source ([ba820ac](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/ba820acb8352ecc831352b301cfa627231cf31d0))


### Documentation

* clone the public repository in the install steps ([8036f53](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/8036f53d2473004d801a5bac0825b9dadf6546c3))
* clone the public repository in the install steps ([43bac10](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/43bac102fee98e9b9761b980ca63bd22f2da0bc7))

## [2.2.2](https://github.com/cardano-foundation/catalyst-tx-verifier/compare/v2.2.1...v2.2.2) (2026-12-21)


### Documentation

* shorten the Image section of the README ([451bf2d](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/451bf2dbc3281fdee211acc9d95311e6f948ede6))
* shorten the Image section of the README ([38fea6d](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/38fea6d88975d394ad29e3a67d0d0b002f8c0a4b))

## 2.2.1

The counting tool steps into the open.

It can be built as an image, and that image remembers the commit it came from. Extract can stop at a chosen block, so an earlier facts file can be rebuilt. When extract speaks JSON, the stream stays clean. A leaderboard goes out only when it names the commit that produced it.

Yaci can be given more time to answer, and the tool reads the metadata Yaci actually returns. If a source rewrites those bytes, a failed digest is marked unverifiable rather than wrong. A published image is never overwritten, and the image is built only from tracked files.
