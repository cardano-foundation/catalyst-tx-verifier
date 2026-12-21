# Rule map

Every clause of the two documents that define the counting, and where the tool applies it.

- **§** = the [Proof of Adoption & Standard](https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard), Part II.
- **A** = its [Additional Guidelines](https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines).
- Code paths are under `catalyst_tx_verifier/`; tests under `tests/`.
- **Input** = the tool doesn't decide it; it reads it from `projects/<slug>/project.yaml` or
  `rulings/<slug>.yaml`. **Process** = a program rule with nothing to compute.

## Standard, Part II

| Clause | Rule | Where |
| --- | --- | --- |
| [§1.1][s1] | Five-day epochs with on-chain boundaries | `models/params.py` `epoch_start`, `epoch_of` |
| [§1.1][s1] | Entry epoch: delivery to the end of the first full epoch after it; window from there to the program end | `schedule.py` `build_schedule`; `test_program_dates` |
| [§1.1][s1] | Counted fees cover the whole measurement period, entry epoch included; floors only in the window | `pipeline.py` `count_project` (period = delivery to program end); `schedule.py` `assess_rhythm` |
| [§1.1][s1] | Common funding source: wallets treated as one | Input: `wallet_groups` (project or ruling); `models/project.py` `group_of` |
| [§1.2][s1] | Submitted target, floor | `registry.py` `load_project` |
| [§2.1][s2] | 40% build, up to 40% adoption, 20% kicker | `params/example.yaml` `payments`; `payments.py` |
| [§2.2][s2] | Bonus is a separate pool | `payments.py` `rank_bonus` |
| [§3.1][s3] | Floor = base floor × √(award ÷ 50,000), rounded to the ADA | `models/params.py` `floor_ada`; `test_floor_and_wallet_tables` |
| [§3.1][s3] | Target above the floor | `registry.py` `load_project` (rejects the declaration otherwise) |
| [§3.2][s3] | Target final | Input: `fee_target_ada`; never recomputed |
| [§3.3][s3] | Guidance bands scale with the same multiplier | `models/params.py` `band`, `ambitious_ceiling_ada` |
| [§3.3][s3] | Two-way scoring of targets | Process (selection) |
| [§4.1][s4] | Footprint: identifiers, message tag, own wallets | `models/project.py` `Entry`, `Project` |
| [§4.1][s4] | Additions count from the day declared; nothing before | `models/project.py` `Entry.active`; `test_before_delivery_and_before_declaration`, `test_tag_only_credits_survive_a_later_contract` |
| [§4.1][s4] | Registered message tag | `params/example.yaml` `message_tag`; `eligibility.py` `has_tag`; `test_message_tag_is_matched_exactly` |
| [§4.1][s4] | Identifiers newly deployed; nothing removed or swapped | Process (checked at Milestone 1) |
| [§4.2][s4] | Clock starts at delivery; missed deadline forfeits adoption, kicker and bonus | `schedule.py` `build_schedule` (`missed_deadline`); `pipeline.py` |
| [§4.3][s4] | No target adjustment | Input |
| [§5.1][s5] | Fee counts when the transaction runs the integration | `eligibility.py` `Engine.runs` |
| [§5.1][s5] | Sending to an address, or tagging an unrelated transaction, is not usage | `eligibility.py` `_runs_entry` (address never matches), `_hit` (tag only without a contract), `runs` (only with the category's substance); `test_sending_to_the_address_is_not_usage`, `test_tag_is_the_identifier_only_without_a_contract` |
| [§5.2][s5] | Own declared wallets never count | `eligibility.py` `_shares` (`Rule.OWN_WALLET`); `test_external_wallet_counts_own_wallet_never` |
| [§5.3][s5] | Oracles: consume the declared feed | `runs`, `_feed_direct` (see A6.4) |
| [§5.3][s5] | Stablecoins: move the verified policy | `runs` (see A6.3) |
| [§5.3][s5] | CIP-0113: mints, transfers, rule updates under the declared policy | `runs` (own policy minted or moved, or own script executed) |
| [§5.3][s5] | CIP-0170: valid signed attestation carrying the declared identifier | `cip170.py`; `tests/test_cip170.py` |
| [§5.4][s5] | Each integration measured separately; overall fraction weighted by target share | `pipeline.py`; `payments.py` `adoption_fraction` |
| [§5.4][s5] | Bonus needs every integration at target; kicker on combined fees | `pipeline.py` (`all_targets`, `_combined`) |
| [§6.1][s6] | External wallet minimum = ⌈floor ÷ 10⌉, distinct wallets, groups once | `models/params.py` `wallets_required`; `counting.py` `count_period` |
| [§6.1][s6] | Below the minimum: treated as below the floor; no bonus, no kicker | `payments.py` `climb`; `pipeline.py` (`minimums`); `test_wallet_minimum_and_broken_rhythm` |
| [§6.2][s6] | Beyond 35% of the period total counts at half | `counting.py` `count_period`; `test_concentration_example` |
| [§6.3][s6] | No day beyond 20% of the period total | `counting.py` `count_period`; `test_daily_cap` |
| [§6.4][s6] | One deterministic pass in a fixed order; public data only; same result on re-run | `pipeline.py` `count_project`; facts file + manifest (`cli.py`); `test_target_reached_then_pace_held` (order independence) |
| [§6.5][s6] | §5 and §6 apply to every measured period on its own totals | `pipeline.py` `count_project` (`count`: measurement, retention) |
| [§7.1][s7] | Epoch floors: 1/12 of target ×3, then 1/6 ×3; one free miss | `schedule.py` `epoch_floors`; `test_epoch_floors_base_case` |
| [§7.2][s7] | 0.85 per miss beyond the allowance; bonus and kicker lost | `schedule.py` `assess_rhythm`; `pipeline.py` (`rhythm_clean`) |
| [§7.3][s7] | Longer windows: half pace for the first half (middle epoch gentle), full pace after; allowance 1 + 1 per 3 earned, max 2 | `schedule.py`; `test_earned_epochs` |
| [§7.4][s7] | Window closes at the program end; floors after the epoch the target was reached no longer apply | `assess_rhythm` (`EpochStatus.WAIVED`); `test_target_lock_waives_later_floors` |
| [§8.1][s8] | Adoption payment formula | `payments.py` `climb`, `adoption_payment` |
| [§8.2][s8] | Worked examples A to D, third miss, below floor | `test_adoption_worked_examples`, `test_third_miss_and_below_floor` |
| [§8.3][s8] | Recomputed after a confirmed challenge; §12 overrides | Re-run with `rulings/`; `pipeline.py` (`section_12_finding`) |
| [§9.1][s9] | Eligibility: target reached by window close, rhythm within allowance, clean record | `pipeline.py` (`bonus_eligible`); `test_no_bonus_eligibility_or_winners_before_window_close` |
| [§9.2][s9] | Ranking score; ties expand the winner list | `payments.py` `ranking_score`, `rank_bonus`; `test_ranking_worked_example` |
| [§9.3][s9] | Winners by cohort size | `models/params.py` `bonus_winner_count` |
| [§9.4][s9] | Up to 50% of the grant, pro rata if above the pool | `rank_bonus`; `test_bonus_pool_is_a_ceiling` |
| [§9.5][s9] | 60% at ranking, 40% if the pace holds over 12 epochs | `rank_bonus`; `payments.py` `retention_met` |
| [§10.1][s10] | Kicker: 20% if average per-epoch fees over 12 epochs ≥ 50% of window pace; pace bounded by floor ÷ 6 and Ambitious ceiling ÷ 6 | `payments.py` `window_pace`, `retention_met`; `test_kicker_pace_bounds` |
| [§10.2][s10] | Kicker numbers published 2 epochs before confirmation | Process |
| [§11.1][s11] | Meters 1, 2, 4, 5, 6, 7, 9, 10 | `pipeline.py` `_meters`, `_period` (wallet meter), `calibration` |
| [§11.1][s11] | Meter 8 (network denominator): trailing [30]-day average of network fees per day, [90]- and [365]-day context, the project's share | `sources/dbsync.py` `network_fees`; `pipeline.py` `network_denominator`, `_network_share`; `test_network_share_over_the_last_complete_days` |
| [§11.1][s11] | Meters 3 (context metrics), 11 (origin split); meter 7's category reference | Not computed: they need data beyond the chain facts the tool extracts |
| [§11.2][s11] | Publication before payment | Process; `export` marks every project `provisional` until its status is `final` (`test_export_keeps_public_fields_only`) |
| [§11.3][s11] | Confirmed flag: exposed activity uncounted, payments recomputed | Input: `rulings/<slug>.yaml`; `eligibility.py` (`Rule.RULING`); `test_rulings_exclude_wallets_transactions_and_reward_periods` |
| [§11.4][s11], [§11.5][s11] | Review, consequences | Process. A ruling is committed only after its finding is shared with the team and published; `findings` links it on the leaderboard (`rulings/_template.yaml`; `test_ruling_findings_are_published_links`) |
| [§12.1][s12] | Confirmed case forfeits unpaid amounts | Input: `section_12_finding`; `test_section_12_finding_forfeits` |
| [§12.2][s12] to [§12.4][s12] | Banned, allowed, ask first | Process; sponsored fees are own-wallet paid and fall under §5.2 |
| [§13.2][s13] | Parameters and tool version frozen | `params/example.yaml`; result manifest (params hash, code sha, facts hash) |
| [§13.1][s13], [§13.3][s13] to [§13.5][s13] | Meta-rules | Process |

## Additional guidelines

| Clause | Rule | Where |
| --- | --- | --- |
| [A1.1][a1] | Deadline 15 January 2027; program end = end of epoch 687 | `params/example.yaml` `program`; `test_program_dates` |
| [A1.2][a1] | Deadline delivery: epoch 680, window 682 to 687 | `schedule.py`; `test_program_dates` |
| [A1.3][a1] | Retention epochs 688 to 699, ending 24 April 2027 21:44:51 UTC | `models/params.py` `retention_first_epoch`; `test_program_dates` |
| [A1.4][a1] | Nothing before Milestone 1 delivery counts | `eligibility.py` `Engine.run` (`delivery`); `test_before_delivery_and_before_declaration` |
| [A2.1][a2] | Targets and floors don't change | Input |
| [A2.2][a2] | Each integration takes the floor and wallet minimum of the full award, with its own wallets | `registry.py` `load_project`; `count_period` per integration |
| [A2.3][a2] | One transaction, two integrations: counts toward both, once in combined totals | `pipeline.py` `_combined`; `test_one_transaction_two_integrations_counts_once_combined` |
| [A3.1][a3] | Proposer stake key is an own wallet | Input: `own_wallets` |
| [A3.2][a3] to [A3.5][a3] | Team, service, related-party wallets; declared at Milestone 1 | Input: `own_wallets` (`role: operator` for A4.6) |
| [A4.1][a4] | Paying wallets = wallets whose funds are spent; co-signing isn't paying; any own payer excludes; equal split | `eligibility.py` `payers`, `_paid`; `test_fee_shared_among_paying_wallets_cosigner_is_not_a_payer` |
| [A4.1][a4] | A fee met from a contract rather than by the paying wallets isn't theirs | `_paid` (`covered`); `test_fee_met_from_a_contract_is_not_the_users` |
| [A4.1][a4] | A CIP-0113 holder's funds at the declared standard contract, under a key stake credential, are that holder's wallet | `_held`; `test_holder_slot_at_declared_standard_contract_pays`, `test_holder_slot_needs_the_declared_contract`, `test_slot_under_a_script_stake_credential_never_pays`, `test_own_stake_key_slot_is_an_own_wallet`, `test_team_topping_up_a_slot_is_funding`, `test_pocket_and_slot_are_one_wallet` |
| [A4.2][a4] | Users the team sends ADA to are team-funded | `eligibility.py` `_funding`; `test_team_funded_users_and_the_token_min_ada`, `test_team_funding_is_seen_whatever_else_the_transaction_spends`, `test_buying_from_the_team_is_not_funding`, `test_funding_before_delivery_is_not_looked_for` |
| [A4.3][a4] | Users' own ADA counts | Default path of `_shares` (`_paid`) |
| [A4.4][a4] | Another organisation paying for its users counts as one wallet | One paying wallet, or Input: `wallet_groups` |
| [A4.5][a4] | Min-ADA with a footprint token, up to 3.5 ADA, isn't funding | `_funding`; `test_team_funded_users_and_the_token_min_ada` |
| [A4.6][a4] | Execution on a user's request: counts for the requesting wallet, up to the prepaid charge; batch shared equally; project-started actions never | `eligibility.py` `_register_request`, `_execution`; `test_execution_counts_for_the_requesting_wallets_up_to_the_charge`, `test_operator_cannot_raise_the_cap_with_its_own_ada`, `test_charge_never_exceeds_what_the_request_locked`, `test_datum_charge_is_backed_by_value` |
| [A4.7][a4] | Requirements: user-signed and paid request at a declared contract; execution spends it; chained steps; visible charge; tag on both; profile declared before the window opens | Input: `execution_profile` (with `declared_at`); `_execution`; `test_project_started_actions_and_missing_requirements_never_count`, `test_chained_steps_and_datum_charge`, `test_profile_must_precede_the_window_and_dates_executions`, `test_chain_order_inside_a_block` |
| [A4.8][a4] | Routes from another chain: operator-paid leg doesn't count | Falls under §5.2 / A4.6 (no request on Cardano) |
| [A5.1][a5] | Common-source wallets count as one | Input: `wallet_groups`; `test_wallet_without_stake_key_and_declared_links` |
| [A5.2][a5] | 35% per integration, on the total after eligibility and grouping, before any discount | `counting.py`; `test_concentration_example` |
| [A5.3][a5] | No stake key: payment credential; declared links | `models/chain.py` `Output.wallet`; `wallet_groups` |
| [A5.4][a5] | Few large users: table before the window | Process |
| [A6.1][a6] | Only footprint transactions | `Engine.runs` |
| [A6.2][a6] | Existing users count when they use the new integration | No special case: `runs` + payer rules |
| [A6.3][a6] | Stablecoin + newly declared script or policy; policy never the only identifier; tag without a contract | `runs` (`role: filter`); `test_stablecoin_needs_the_asset_and_an_own_script` |
| [A6.4][a6] | Oracle: feed consumed directly, or a declared stored price written by a transaction that verified the feed | `runs`, `_feed_direct` (`role: feed`, `stored_price`); `test_oracle_feed_direct_stored_and_price_dependent` |
| [A6.5][a6] | Shared contract never the only identifier | `role: filter` never satisfies `runs`; `test_shared_contract_is_never_the_only_identifier` |
| [A6.6][a6] | Intermediate states count | `Tx.moves_policy` (asset spent or recreated) + own script executed |
| [A6.7][a6] | Recurring transactions count when external wallets pay | No special case |
| [A6.8][a6] | Shared by two projects: payers external to both | `_shares` (`others`); `test_shared_by_two_projects` |
| [A7.1][a7], [A7.3][a7] to [A7.5][a7] | Rewards | Process |
| [A7.2][a7] | Rewards for transacting switch off; transactions made while one is live are uncounted | Input: `excluded_intervals`; `eligibility.py` (`Rule.REWARD`) |

[s1]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-1.-definitions-and-the-direction
[s2]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-2.-the-three-payments
[s3]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-3.-at-selection
[s4]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-4.-the-milestone-1-checkpoint
[s5]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-5.-what-counts
[s6]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-6.-what-counts-at-a-discount-or-not-at-all
[s7]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-7.-the-rhythm
[s8]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-8.-the-adoption-payment
[s9]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-9.-the-bonus
[s10]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-10.-the-kicker
[s11]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-11.-publication-meters-and-flags
[s12]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-12.-never-pay-for-engagement
[s13]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard#id-13.-meta-rules
[a1]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-1.-dates
[a2]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-2.-targets-and-integrations
[a3]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-3.-own-wallets
[a4]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-4.-who-pays
[a5]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-5.-wallets-and-concentration
[a6]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-6.-what-counts
[a7]: https://docs.projectcatalyst.io/open-funding/funding-basics/proof-of-adoption-and-standard/proof-of-adoption-and-standard-additional-guidelines#id-7.-rewards
