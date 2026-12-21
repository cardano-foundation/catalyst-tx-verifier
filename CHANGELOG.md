# Changelog

## 2.2.1

First public release. Private 2.2.0 stays private.

### Features

* Build the image with melange and apko.
* End extract at a given block with `--until`.
* Record the build commit when the tool runs without git.
* Record the image commit, and refuse to publish a leaderboard that names no commit.

### Bug Fixes

* Ask git before reading the commit stamp.
* Build the commit stamp at build time, and trust it only outside a checkout.
* Keep extract's stdout pure NDJSON with `--log-format json`.
* Never overwrite a published image, and build only tracked files.
* Search for a repository the way git does, and make a missing commit loud.
* Take the image build backend from Wolfi, not unpinned from PyPI.
* Read Yaci `cbor_metadata`, add `--http-timeout`, and flag digests over re-encoded metadata.
