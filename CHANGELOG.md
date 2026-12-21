# Changelog

## 2.2.1

The counting tool steps into the open.

It can be built as an image, and that image remembers the commit it came from. Extract can stop at a chosen block, so an earlier facts file can be rebuilt. When extract speaks JSON, the stream stays clean. A leaderboard goes out only when it names the commit that produced it.

Yaci can be given more time to answer, and the tool reads the metadata Yaci actually returns. If a source rewrites those bytes, a failed digest is marked unverifiable rather than wrong. A published image is never overwritten, and the image is built only from tracked files.
