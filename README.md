# catalyst-tx-verifier

The counting tool of the Catalyst Pilot. It reads public Cardano chain data and applies the
counting rules of the [Proof of Adoption & Standard][standard] (Part II, "§" references) and its
[Additional Guidelines][guidelines] ("A" references). For each project it works out the counted
fees, the rhythm against the epoch floors, the adoption payment, kicker and bonus, and the public
meters.

Anyone can run it. A project team can count its own transactions with the same rules and the same
parameters as the program, and get the same numbers from the same chain data.

The tool computes figures; it decides no payment. [`RULES.md`](RULES.md) maps each clause of both
documents to the code that applies it and the test that checks it.

Related documents on docs.projectcatalyst.io:

- [Proof of Adoption & Standard][standard]: Part II is the rulebook the tool implements
- [Additional Guidelines][guidelines]: dates, own wallets, who pays, concentration, rewards
- [Integration Guides][guides]: what counts in each category
  ([oracles][oracles], [stablecoins][stablecoins], [CIP-0113][cip113], [CIP-0170][cip170])
- [Analytics][analytics]: the Dune dashboard and the leaderboard

## How it works

```
projects/<slug>/project.yaml ─┐
params/<program>.yaml ────────┼─► extract ──► facts.json ──► count ──► artifacts/<slug>.json
rulings/<slug>.yaml ──────────┘   (chain)                    (offline)
```

- `extract` reads the chain once and writes a facts file: every transaction on each project's
  declared footprint, in a form that doesn't depend on the chain source. `--until <block>` ends
  at a given block instead of the chain tip, so an earlier run's facts file can be rebuilt.
- `count` reads only the facts file. The same facts file, parameters and project declarations
  give the same result, byte for byte ([§6.4][s6]). Each result carries a manifest with the tool
  version, the code commit, the chain tip, and the hashes of the parameters, the project
  declaration and the facts file.

`validate` and `schedule` check a declaration and print the schedule it gives. The program uses
three more commands to publish the leaderboard (`cohort`, `export`, `publish`); counting doesn't
need them.

## Requirements

- Python 3.12.6 or later (`keri` needs it)
- [uv](https://docs.astral.sh/uv/)
- libsodium, which `keri` loads when the tool starts: without it every command fails, `--help`
  included
  - Debian/Ubuntu: `sudo apt install libsodium23`
  - macOS: `brew install libsodium`
- Read access to chain data: a [cardano-db-sync][dbsync] database, or a [Yaci Store][yaci]
  instance with its Blockfrost-compatible API (see [Chain sources](#chain-sources))

## Install

```bash
git clone https://github.com/cardano-foundation/catalyst-tx-verifier-private.git
cd catalyst-tx-verifier-private
uv sync --extra dbsync
cp .env.example .env
```

Leave out `--extra dbsync` if you only read Yaci Store or count existing facts files.

## Count your own project

This walks through counting one project's transactions from scratch. The commands run from the
repository folder; your own files go outside it (`../`), because any untracked file in the checkout
marks the result's code commit as `-dirty`.

### 1. Make a registry folder

The tool reads three things: a parameter set, a folder of project declarations, and a folder of
rulings. `params/example.yaml` holds the Catalyst Pilot 2026 values and is the default, so a
Pilot project only needs its own declaration:

```
../my-registry/
  projects/
    my-project/
      project.yaml
  rulings/            # empty: rulings are review outcomes the program adds
```

### 2. Declare the project

`../my-registry/projects/my-project/project.yaml` holds what the project declared at submission and
at Milestone 1: the award, each integration's fee target, the delivery date, the footprint
([§4.1][s4]) and the team's own wallets ([§5.2][s5], [A3][a3]). A stablecoin project with one
validator:

```yaml
slug: my-project
name: "My project"
award_ada: 100000
integrations:
  - category: stablecoins            # stablecoins | oracles | cip113 | cip170
    fee_target_ada: 700              # the target declared at submission
milestones:
  m1_delivery: "2027-01-10"          # counting starts here
footprint:
  - integration: stablecoins
    kind: script_hash                # your validator
    value: "<script hash>"
    declared_at: "2027-01-10"
  - integration: stablecoins
    kind: asset_policy
    role: filter                     # the verified stablecoin it moves
    value: "<stablecoin policy id>"
    declared_at: "2027-01-10"
  - kind: message_tag                # catalyst-pilot-2026:my-project in each transaction
    value: my-project
    declared_at: "2027-01-10"
own_wallets:
  - kind: stake_key
    value: "stake1..."               # the proposer key, and every team or service wallet
```

[What a project declares](#what-a-project-declares) lists the optional fields.

### 3. Check the declaration

```bash
uv run catalyst-tx-verifier --projects ../my-registry/projects --rulings ../my-registry/rulings validate
```

```text
params example  sha256 896bf939ad52

my-project  award 100,000  M1 2027-01-10  window 681-687 (7 epochs, allowance 1)
  stablecoins  target   700  floor  255  wallets  26  credible        footprint entries 3
  own wallets 1 (operators 0)

1 project(s) OK
```

The floor and wallet minimum come from the award ([§3.1][s3], [§6.1][s6]). A target at or below
the floor, a misspelled field or a malformed value stops here with `error: <message>`.

`schedule` prints the window and the floor of each epoch ([§7][s7]):

```bash
uv run catalyst-tx-verifier --projects ../my-registry/projects --rulings ../my-registry/rulings \
  schedule --project my-project --delivery 2027-01-10
```

```text
delivery 2027-01-10 (epoch 679); entry epoch ends 2027-01-19 21:44:51 UTC
window epochs 681-687 (7), allowance 1 miss(es)

stablecoins: target 700 ADA, floor 255 ADA, 26 wallets
  epoch 681  from 2027-01-19  floor 50.000000 ADA
  …
  epoch 687  from 2027-02-18  floor 100.000000 ADA
```

### 4. Point the tool at chain data

With cardano-db-sync, put its connection in `.env`:

```bash
DBSYNC_HOST=db-sync.example.org
DBSYNC_PORT=5432
DBSYNC_NAME=cexplorer
DBSYNC_USER=readonly
DBSYNC_PASSWORD=...
```

With Yaci Store, export its API base instead, or pass it as `--url`:

```bash
export YACI_URL=http://localhost:8080/api/v1/blockfrost
```

### 5. Extract

```bash
uv run catalyst-tx-verifier --projects ../my-registry/projects --rulings ../my-registry/rulings \
  extract --source dbsync --project my-project --out ../facts.json --progress
```

or, from Yaci Store, `--source yaci`. The facts file holds every transaction on the footprint from
Milestone 1 delivery to the chain tip. Keep it: with the parameters and the declarations it
is all `count` needs, and the manifest records its hash.

### 6. Count

```bash
uv run catalyst-tx-verifier --projects ../my-registry/projects --rulings ../my-registry/rulings \
  count --facts ../facts.json --project my-project --out ../artifacts/
```

`count` prints one line per project and writes `../artifacts/my-project.json`. For a project at the
end of the program, the line looks like this:

```text
steady                       final  counted 333.249994 ADA  adoption 20000.000000 ADA  kicker 10000.000000 ADA
results written to ../artifacts/
```

The status is `in-progress` until the window closes, `window-closed` until the retention period
ends, then `final` (or `milestone-1-not-delivered`, `milestone-1-deadline-missed`).

### 7. Read the result

`../artifacts/my-project.json` breaks each figure down. Amounts are in ADA, as decimal strings.

- `funnel`: the fees the footprint produced, what each rule removed (`not_eligible_ada`, keyed by
  clause, for example `"§5.2"` for fees paid by own wallets), what the concentration discount and
  the daily cap removed, and the counted total.
- `integrations.<category>`: the target and floor, `measurement_period` (eligible and counted
  fees, external wallets against the minimum, the top wallets), `rhythm` (each window epoch
  against its floor, misses), `climb` and `fraction` ([§8][s8]), and `epochs` and `daily`
  breakdowns that add up to the counted total.
- `combined`: the counted fees across integrations, each transaction once (the `count` line's
  figure); `schedule`: the delivery epoch, window and retention period.
- `adoption`, `kicker`, `bonus`, `retention`: the payments and what they depend on ([§8][s8] to
  [§10][s10]).
- `rejections`: every transaction that didn't count, with the rule that excluded it.
- `meters`: the public meters of [§11.1][s11].
- `manifest`: what produced the result. Two runs with the same hashes give the same file.

## Chain sources

| Source | Module | Use |
| --- | --- | --- |
| cardano-db-sync (Postgres) | `sources/dbsync.py` | Reference source. Reads in a read-only session, every statement under a timeout (`--statement-timeout`, default 120 s), in bounded chunks; a lost connection stops the run without retrying |
| Yaci Store (Blockfrost-compatible API) | `sources/yaci.py` | Second source, for teams without db-sync. `--http-timeout` sets the request timeout (default 30 s) |

Both find the same transactions and give the same count. Yaci Store differs:

- no metadata search: an integration identified only by its message tag needs db-sync;
- no network-wide fees: `network_fees_by_day` is absent and the network denominator
  ([§11.1][s11], meter 8) stays empty;
- `size` may be missing, leaving the fee-per-byte meter empty;
- `metadata_cbor` is re-encoded, so a failed CIP-0170 digest is `digest-unverifiable`: count
  CIP-0170 projects from db-sync.

`network` in the parameter set (`mainnet`, `preprod`, `preview` or `devnet`) selects the address
encodings used to find transactions; counting doesn't depend on it.

## Command reference

| Command | Reads | Writes |
| --- | --- | --- |
| `validate` | parameters, projects | prints floors, wallet minimums and windows |
| `schedule --project --delivery` | parameters, one project | prints the epoch floors |
| `extract --source dbsync\|yaci --out` | chain | facts file |
| `count --facts --out` | facts file | one result per project; with no `--project`, also `_cohort.json` (bonus ranking) |
| `cohort`, `export`, `publish` | the Catalyst platform, count results | the public leaderboard (program use) |

The registry options `--params`, `--projects` and `--rulings` come before the command. Their
defaults are this repository's examples. Every command has `--help`. A wrong argument ends with a
usage message and exit code 2; a configuration or chain error ends with `error: <message>` and
exit code 1.

`extract` options: `--project <slug>` (one project instead of every delivered one), `--until
<block>`, `--url` (Yaci), `--statement-timeout`, `--http-timeout`, `--progress`, and
`--log-format json`, which makes every line on stdout a JSON object (for log collectors such as
Grafana Loki); errors go to stderr.

CIP-0170 ([§5.3][s5]): `count` follows each signer's authority on chain (AUTH_BEGIN, AUTH_END),
reads the credential and checks each attestation's digest against the raw metadata bytes. These
are not signature checks, so the result marks `integrations.cip170.provisional: true`. Signature
checks are a second step, off by default: `--enforce-attestation-verification` with
`--attestation-verdicts verdicts.json` reads `{tx_hash: {signer AID: true|false}}` from an
external KERI verifier.

## What a project declares

Beyond the fields in step 2, a `project.yaml` can carry:

```yaml
milestones:
  m1_delivery: "2026-12-01"          # date or UTC datetime; counting starts here

footprint:
  - integration: stablecoins         # omit for project-wide entries (message tag)
    kind: script_hash                # script_hash | mint_policy | asset_policy | address
                                     # | attestation_identifier | attestation_issuer | message_tag
    role: identifier                 # identifier (default) | filter | feed | stored_price
    value: "<hash, policy id, address, identifier; for message_tag the project id>"
    declared_at: "2026-12-01"
    # asset_name: "<hex>"            # asset_policy only

  - integration: cip170              # CIP-0170, every user with their own identifier
    kind: attestation_issuer
    value: "<issuer AID>"
    credential_schema: "<schema SAID of the users' credential>"
    attested_label: 1170             # the metadata label the attestations cover
    declared_at: "2026-12-01"
  # kind: attestation_identifier declares one signer AID instead; the two fields are optional there

own_wallets:
  - { kind: stake_key, value: "stake1...", role: operator }   # role only for A4.6 operators

wallet_groups:                       # wallets that count as one (A5.1, A5.3)
  - name: "hospital-a"
    members: [{ kind: stake_key, value: "stake1..." }]

execution_profile:                   # A4.6 / A4.7
  declared_at: "2026-12-01"          # before the window opens
  request_scripts: ["<script hash>"]
  chain_scripts: ["<script hash>"]
  max_chain_length: 2
  charge:
    method: collection_address       # or datum_field
    collection_addresses: ["addr1..."]
    # datum_path: "fields.1.int"
```

Message tag (§4.1): every footprint transaction carries a CIP-20 message whose `msg` list holds
`catalyst-pilot-2026:<project-name>` as one whole element, for example
`{"674": {"msg": ["catalyst-pilot-2026:example-project"]}}`. The footprint entry is
`{kind: message_tag, value: example-project}`.

Roles: `identifier` is the project's own, newly declared identifier. `filter` is a verified
stablecoin policy or a shared standard contract: required where the category asks for it, never
enough alone. A CIP-0113 project declares the standard's base contract as a `script_hash` filter:
holders' funds there, under a key stake credential, then count as the holder's wallet.
`feed` is the declared oracle feed; `stored_price` a declared output holding a price
written from it.

Floors and wallet minimums in `project.yaml` are checked against the Standard on load; a mismatch
is an error. So is an unknown or misspelled field in `project.yaml`, a ruling or the parameter set.

## Image

Built with melange and apko, without a Dockerfile. melange (`melange.yaml`) installs the tool and
its locked dependencies (`uv.lock`, hashes checked) into a signed apk and writes the commit
into the package as `COMMIT`; apko (`apko.yaml`) assembles that apk and the Wolfi base packages
into a nonroot image with no shell. mise pins both tools.

```
mise install                  # melange and apko, at the versions in mise.toml
mise run image-local          # build for this machine and load catalyst-tx-verifier:dev into Docker
mise run image-test           # validate the examples inside it; check its commit is the one built
```

The build needs Docker. It copies only the files git tracks, so `.env`, `.venv`, `artifacts/` and
any untracked file never reach the image. A build from uncommitted changes is marked `-dirty`.
Pass your files with `--params`, `--projects` and
`--rulings`: the defaults point at the examples in a checkout, which the image doesn't have.

Releases. Release Please keeps a release PR open on main, built from the conventional commit
titles (`feat:` a minor version, `fix:` a patch). Merging it sets the version in
`pyproject.toml`, `uv.lock` and `__init__.py` (the `tool_version` in every manifest), tags
`vX.Y.Z`, and runs the Publish workflow. That builds the image with the same mise tasks, refuses
one built from uncommitted files or whose version isn't the tag, and pushes
`ghcr.io/cardano-foundation/catalyst-tx-verifier:X.Y.Z`. There is no `latest` tag. To retry a
failed publish, run Publish by hand from the release tag.

## Development

```bash
uv run pytest --cov            # fails below the coverage floor in pyproject.toml
uv run ruff check
uv run ruff format --check     # uv run ruff format rewrites the files
uv run mypy
```

CI (`.github/workflows/ci.yml`) runs the same four on every pull request and every push to
`main`, after `uv sync --locked --all-extras`.

`tests/test_golden.py` counts and exports the scenario in `tests/golden/scenario.py` and compares
the files, byte for byte, with `tests/golden/expected/`. When a change to the counting or to the
files is meant, regenerate them and review their diff with the change:

```bash
UPDATE_GOLDEN=1 uv run pytest tests/test_golden.py
```

## Layout

```
params/example.yaml        example parameter set (the Catalyst Pilot 2026 values)
projects/example-project/  example project declaration
rulings/_template.yaml     template for confirmed review outcomes
catalyst_tx_verifier/      the tool; cli.py is the command line
  models/                  data models and their validation (pydantic)
  sources/                 chain backends (db-sync, Yaci) and the facts file
tests/                     the Standard's tables and worked examples, rule by rule
```

`RULES.md` says which module applies each clause.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).

[standard]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard
[guidelines]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines
[guides]: https://docs.projectcatalyst.io/open-funding/funding-basics/integration-guides
[oracles]: https://docs.projectcatalyst.io/open-funding/funding-basics/integration-guides/oracles-real-time-data-feeds
[stablecoins]: https://docs.projectcatalyst.io/open-funding/funding-basics/integration-guides/stablecoins-building-with-verified-stablecoin-asset-policies
[cip113]: https://docs.projectcatalyst.io/open-funding/funding-basics/integration-guides/programmable-tokens-cip-0113
[cip170]: https://docs.projectcatalyst.io/open-funding/funding-basics/integration-guides/on-chain-identity-cip-0170
[analytics]: https://docs.projectcatalyst.io/open-funding/funding-basics/integration-guides/analytics-dune-and-cardano-leaderboard
[dbsync]: https://github.com/IntersectMBO/cardano-db-sync
[yaci]: https://github.com/bloxbean/yaci-store
[s3]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-3.-at-selection
[s4]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-4.-the-milestone-1-checkpoint
[s5]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-5.-what-counts
[s6]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-6.-what-counts-at-a-discount-or-not-at-all
[s7]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-7.-the-rhythm
[s8]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-8.-the-adoption-payment
[s10]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-10.-the-kicker
[s11]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-11.-publication-meters-and-flags
[a3]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-3.-own-wallets
