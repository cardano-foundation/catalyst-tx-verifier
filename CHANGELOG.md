# Changelog

## [2.2.3](https://github.com/cardano-foundation/catalyst-tx-verifier/compare/v2.2.2...v2.2.3) (2026-12-21)


### Bug Fixes

* check out with actions/checkout v7.0.1 in the publish workflow ([4fa1007](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/4fa100725e85137c03b40cee71ce60e3ec5c9c2d79a1ab65ce67543f36d71303))
* check out with actions/checkout v7.0.1 in the publish workflow ([e32392f](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/e32392ffb6b913afca8278c2b2591e9accb3c1c8271080014070e29397ac6a56))
* label the image with the public repository as its source ([8af1935](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/8af1935a061f093f356863c085fd7e6b8d477db6d922bf1b10248c6d49cfc2f4))
* label the image with the public repository as its source ([d9ef2af](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/d9ef2af7c7de192f8ef6600628055264b1ba49a7b8ed240a2dd6f137e44afe2b))


### Documentation

* clone the public repository in the install steps ([78d8685](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/78d86858ecbd36b7d2542b178d2b9e94fd66c20568fab6e44a132045398d687f))
* clone the public repository in the install steps ([cf428c0](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/cf428c0cf6ac71213b8f31c6db61c9fc804e199000708b79f074a18bab3661f3))

## [2.2.2](https://github.com/cardano-foundation/catalyst-tx-verifier/compare/v2.2.1...v2.2.2) (2026-12-21)


### Documentation

* shorten the Image section of the README ([af71ada](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/af71adaf364c2db587a4ff3d7f70b897565bfc4c307403d0b102a2ca9fcf55d3))
* shorten the Image section of the README ([859cf78](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/859cf785d2daffaa30cb785843ffdf95c193dd28650bcf4b164afdc27f1ede3a))

## 2.2.1

The counting tool steps into the open.

It can be built as an image, and that image remembers the commit it came from. Extract can stop at a chosen block, so an earlier facts file can be rebuilt. When extract speaks JSON, the stream stays clean. A leaderboard goes out only when it names the commit that produced it.

Yaci can be given more time to answer, and the tool reads the metadata Yaci actually returns. If a source rewrites those bytes, a failed digest is marked unverifiable rather than wrong. A published image is never overwritten, and the image is built only from tracked files.
