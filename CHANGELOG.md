# Changelog

## [2.2.2](https://github.com/cardano-foundation/catalyst-tx-verifier/compare/v2.2.1...v2.2.2) (2026-12-21)


### Documentation

* shorten the Image section of the README ([af71ada](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/af71adaf364c2db587a4ff3d7f70b897565bfc4c307403d0b102a2ca9fcf55d3))
* shorten the Image section of the README ([859cf78](https://github.com/cardano-foundation/catalyst-tx-verifier/commit/859cf785d2daffaa30cb785843ffdf95c193dd28650bcf4b164afdc27f1ede3a))

## 2.2.1

The counting tool steps into the open.

It can be built as an image, and that image remembers the commit it came from. Extract can stop at a chosen block, so an earlier facts file can be rebuilt. When extract speaks JSON, the stream stays clean. A leaderboard goes out only when it names the commit that produced it.

Yaci can be given more time to answer, and the tool reads the metadata Yaci actually returns. If a source rewrites those bytes, a failed digest is marked unverifiable rather than wrong. A published image is never overwritten, and the image is built only from tracked files.
