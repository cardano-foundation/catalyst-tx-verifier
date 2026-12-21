"""§5 and Additional Guidelines 3, 4, 6: which fees count, and for whom."""

from datetime import timedelta

from pycardano import Address, ScriptHash, VerificationKeyHash
from catalyst_tx_verifier.eligibility import Engine
from catalyst_tx_verifier.models.chain import Output
from catalyst_tx_verifier.models.project import Charge, ExcludedInterval, ExecutionProfile

from helpers import (
    DECLARED,
    DELIVERY,
    FEED,
    PARAMS,
    POLICY,
    REQ,
    SCRIPT,
    STORE,
    USDM,
    day,
    entry,
    h,
    out,
    project,
    tx,
)

TAG = {"674": {"msg": ["catalyst-pilot-2026:demo"]}}
TAG_ENTRY = entry("message_tag", "demo")


def run(p, txs, others=None, params=PARAMS, verdicts=None):
    return Engine(p, params, others, verdicts).run(txs)


def credited(res):
    return {(c.tx[:8], c.integration, c.wallet): c.lovelace for c in res.credits}


def rules(res):
    return sorted({r.rule for r in res.rejections})


def script_tx(name, wallet, when=None, **kw):
    """A user spends from the declared script and pays the fee."""
    return tx(name, when or day(1), inputs=[out(wallet), out(script=SCRIPT)], **kw)


P113 = project(footprint=[entry("script_hash", SCRIPT, "cip113")])


def test_external_wallet_counts_own_wallet_never():  # §5.1, §5.2, A4.1
    res = run(P113, [script_tx("a", "alice"), script_tx("b", "team")])
    assert [c.wallet for c in res.credits] == ["s:" + h("alice")]
    assert res.credits[0].lovelace == 200_000
    assert rules(res) == ["§5.2"]


def test_sending_to_the_address_is_not_usage():  # §5.1
    pay_in = tx("a", day(1), inputs=[out("alice")], outputs=[out(script=SCRIPT)])
    assert run(P113, [pay_in]).credits == []


def test_before_delivery_and_before_declaration():  # A1.4, §4.1
    late = project(footprint=[entry("script_hash", SCRIPT, "cip113", declared=day(5, 0))])
    res = run(late, [script_tx("early", "alice", day(4)), script_tx("ok", "alice", day(5))])
    assert len(res.credits) == 1 and res.credits[0].tx == h("ok", 64)
    assert run(P113, [script_tx("pre", "alice", DELIVERY - timedelta(hours=1))]).credits == []


def test_invalid_transaction_ran_nothing():  # §5.1
    assert run(P113, [script_tx("a", "alice", valid=False)]).credits == []


def test_fee_shared_among_paying_wallets_cosigner_is_not_a_payer():  # A4.1
    t = tx("a", day(1), fee=300_000, inputs=[out("alice"), out("bob"), out("alice"), out(script=SCRIPT)])
    res = run(P113, [t])
    assert sorted(c.lovelace for c in res.credits) == [150_000, 150_000]
    mixed = tx("b", day(1), inputs=[out("alice"), out("team"), out(script=SCRIPT)])
    assert run(P113, [mixed]).credits == []


def test_only_script_inputs_have_no_paying_wallet():  # A4.1
    res = run(P113, [tx("a", day(1), inputs=[out(script=SCRIPT)])])
    assert res.credits == [] and rules(res) == ["A4.1"]


def test_wallet_without_stake_key_and_declared_links():  # A5.3, A5.1
    enterprise = out(None)
    p = project(footprint=[entry("script_hash", SCRIPT, "cip113")])
    p.groups = {"s:" + h("alice"): "group:acme", "s:" + h("bob"): "group:acme"}
    txs = [
        tx("a", day(1), inputs=[enterprise, out(script=SCRIPT)]),
        script_tx("b", "alice"),
        script_tx("c", "bob"),
    ]
    wallets = {c.wallet for c in run(p, txs).credits}
    assert wallets == {"p:" + enterprise.pay, "group:acme"}


def test_stablecoin_needs_the_asset_and_an_own_script():  # A6.3, A6.6
    p = project(
        cats={"stablecoins": 600},
        footprint=[
            entry("script_hash", SCRIPT, "stablecoins"),
            entry("asset_policy", USDM, "stablecoins", role="filter"),
        ],
    )
    usd = {USDM: {"55": 10}}
    moves = tx(
        "a",
        day(1),
        inputs=[out("alice"), out(script=SCRIPT, assets=usd)],
        outputs=[out(script=SCRIPT, assets=usd)],
    )
    no_asset = script_tx("b", "alice")
    plain_transfer = tx("c", day(1), inputs=[out("alice", assets=usd)], outputs=[out("bob", assets=usd)])
    res = run(p, [moves, no_asset, plain_transfer])
    assert [c.tx for c in res.credits] == [h("a", 64)]
    assert "A6.3" in rules(res)


def test_tag_is_the_identifier_only_without_a_contract():  # §4.1, A6.3, §5.1
    usd = {USDM: {"55": 10}}
    tagged_pay = tx(
        "a", day(1), inputs=[out("alice", assets=usd)], outputs=[out("bob", assets=usd)], metadata=TAG
    )
    tagged_unrelated = tx("b", day(1), inputs=[out("alice")], outputs=[out("bob")], metadata=TAG)
    no_contract = project(
        cats={"stablecoins": 600},
        footprint=[TAG_ENTRY, entry("asset_policy", USDM, "stablecoins", role="filter")],
    )
    res = run(no_contract, [tagged_pay, tagged_unrelated])
    assert [c.tx for c in res.credits] == [h("a", 64)]
    with_contract = project(
        cats={"stablecoins": 600},
        footprint=[
            TAG_ENTRY,
            entry("script_hash", SCRIPT, "stablecoins"),
            entry("asset_policy", USDM, "stablecoins", role="filter"),
        ],
    )
    assert run(with_contract, [tagged_pay]).credits == []


def test_oracle_feed_direct_stored_and_price_dependent():  # A6.4
    p = project(
        cats={"oracles": 600},
        footprint=[
            entry("script_hash", SCRIPT, "oracles"),
            entry("script_hash", FEED, "oracles", role="feed"),
            entry("script_hash", STORE, "oracles", role="stored_price"),
        ],
    )
    update = tx(
        "update",
        day(1, 1),
        inputs=[out("team")],
        scripts=[FEED],
        outputs=[out(script=STORE, tx=h("update", 64), ix=0)],
    )
    manual = tx(
        "manual", day(1, 1), inputs=[out("team")], outputs=[out(script=STORE, tx=h("manual", 64), ix=0)]
    )
    direct = script_tx("direct", "alice", scripts=[FEED])
    borrow = script_tx("borrow", "bob", refs=[update.outputs[0]])
    fallback = script_tx("fallback", "carol", refs=[manual.outputs[0]])
    supply = script_tx("supply", "dave")
    res = run(p, [update, manual, direct, borrow, fallback, supply])
    assert sorted(c.wallet for c in res.credits) == sorted(["s:" + h("alice"), "s:" + h("bob")])
    assert "A6.4" in rules(res)


def test_shared_contract_is_never_the_only_identifier():  # A6.5
    shared = h("shared")
    p = project(
        footprint=[
            entry("asset_policy", POLICY, "cip113"),
            entry("script_hash", shared, "cip113", role="filter"),
        ]
    )
    other_token = tx("a", day(1), inputs=[out("alice"), out(script=shared)])
    own_token = tx("b", day(1), inputs=[out("alice"), out(script=shared, assets={POLICY: {"aa": 1}})])
    assert [c.tx for c in run(p, [other_token, own_token]).credits] == [h("b", 64)]


def test_team_funded_users_and_the_token_min_ada():  # A4.2, A4.5
    p = project(footprint=[entry("asset_policy", POLICY, "cip113")])
    token = {POLICY: {"aa": 1}}
    fund = tx("fund", day(1, 1), inputs=[out("team")], outputs=[out("bob", lovelace=10_000_000)])
    with_token = tx(
        "drop",
        day(1, 1),
        inputs=[out("team")],
        outputs=[
            out("carol", lovelace=3_000_000, assets=token),
            out("dave", lovelace=6_000_000, assets=token),
        ],
    )
    use = [
        tx(f"use-{w}", day(2), inputs=[out(w, assets=token)], outputs=[out("zed", assets=token)])
        for w in ("alice", "bob", "carol", "dave")
    ]
    before = tx("bob-before", day(0), inputs=[out("bob", assets=token)], outputs=[out("zed", assets=token)])
    res = run(p, [fund, with_token, before] + use)
    assert {c.tx for c in res.credits} == {h("use-alice", 64), h("use-carol", 64), h("bob-before", 64)}
    assert "A4.2" in rules(res)


def test_shared_by_two_projects():  # A6.8
    other = project("other", footprint=[entry("script_hash", POLICY, "cip113")])
    other.own = {"s:" + h("otherteam")}

    def both(name, w):
        return tx(name, day(1), inputs=[out(w), out(script=SCRIPT), out(script=POLICY)])

    res = run(P113, [both("a", "alice"), both("b", "otherteam")], others=[other])
    assert [c.tx for c in res.credits] == [h("a", 64)]


def test_rulings_exclude_wallets_transactions_and_reward_periods():  # §11.3, A7.2
    p = project(footprint=[entry("script_hash", SCRIPT, "cip113")])
    p.excluded_wallets = {"s:" + h("bob")}
    p.excluded_txs = {h("c", 64)}
    p.excluded_intervals = [ExcludedInterval(start=day(10, 0), end=day(11, 0))]
    txs = [
        script_tx("a", "alice"),
        script_tx("b", "bob"),
        script_tx("c", "carol"),
        script_tx("d", "dave", day(10)),
    ]
    res = run(p, txs)
    assert [c.tx for c in res.credits] == [h("a", 64)]
    assert rules(res) == ["A7.2", "§11.3"]


# --- A4.6 / A4.7 execution on a user's request --------------------------------


def exec_project(method="collection_address", max_links=1, declared=DECLARED):
    collect = out("team")
    profile = ExecutionProfile(
        request_scripts=frozenset([REQ]),
        chain_scripts=frozenset([SCRIPT]),
        max_chain_length=max_links,
        charge=Charge(
            method=method, collection_creds=frozenset([collect.pay]), datum_path=("fields", "1", "int")
        ),
        declared_at=declared,
    )
    p = project(
        cats={"oracles": 600},
        profile=profile,
        footprint=[
            TAG_ENTRY,
            entry("script_hash", SCRIPT, "oracles"),
            entry("script_hash", FEED, "oracles", role="feed"),
        ],
    )
    return p, collect


def request(name, wallet, when, tagged=True, datum=None):
    return tx(
        name,
        when,
        inputs=[out(wallet)],
        metadata=TAG if tagged else None,
        outputs=[out(script=REQ, tx=h(name, 64), ix=0, datum=datum)],
    )


def execution(
    name,
    when,
    spends,
    fee=400_000,
    charge=0,
    collect=None,
    tagged=True,
    outputs=(),
    operator_in=5_000_000,
    operator_back=None,
    block_index=0,
):
    """The operator pays the fee from its own input and takes its change back; the charge goes
    from the user's request to the collection address."""
    outs = list(outputs)
    if charge:
        outs.append(collect.model_copy(update={"lovelace": charge, "tx": h(name, 64), "ix": 9}))
    back = operator_in - fee if operator_back is None else operator_back
    if back:
        outs.append(out("operator", lovelace=back, tx=h(name, 64), ix=8))
    return tx(
        name,
        when,
        fee=fee,
        inputs=[out("operator", lovelace=operator_in), out(script=SCRIPT)] + list(spends),
        scripts=[FEED],
        metadata=TAG if tagged else None,
        outputs=outs,
        block_index=block_index,
    )


def test_execution_counts_for_the_requesting_wallets_up_to_the_charge():
    p, collect = exec_project()
    r1, r2 = request("r1", "alice", day(1, 1)), request("r2", "bob", day(1, 2))
    batch = execution(
        "x", day(1, 3), [r1.outputs[0], r2.outputs[0]], fee=400_000, charge=300_000, collect=collect
    )
    res = run(p, [r1, r2, batch])
    got = credited(res)
    assert got[(h("x", 8), "oracles", "s:" + h("alice"))] == 150_000  # fee/2 = 200k, capped at charge/2
    assert got[(h("x", 8), "oracles", "s:" + h("bob"))] == 150_000
    assert all(c.via == "execution" for c in res.credits)


def test_project_started_actions_and_missing_requirements_never_count():
    p, collect = exec_project()
    liquidation = execution("liq", day(1), [], charge=500_000, collect=collect)
    untagged_req = request("r1", "alice", day(1, 1), tagged=False)
    x1 = execution("x1", day(1, 2), [untagged_req.outputs[0]], charge=500_000, collect=collect)
    own_req = request("r2", "team", day(1, 3))
    x2 = execution("x2", day(1, 4), [own_req.outputs[0]], charge=500_000, collect=collect)
    good_req = request("r3", "carol", day(1, 5))
    x3 = execution("x3", day(1, 6), [good_req.outputs[0]], charge=500_000, collect=collect, tagged=False)
    reference_only = tx(
        "x4",
        day(1, 7),
        inputs=[out("operator"), out(script=SCRIPT)],
        scripts=[FEED],
        refs=[good_req.outputs[0]],
        metadata=TAG,
    )
    res = run(p, [liquidation, untagged_req, x1, own_req, x2, good_req, x3, reference_only])
    assert res.credits == []
    assert {"A4.6", "A4.7"} <= set(rules(res))


def test_chained_steps_and_datum_charge():
    p, _ = exec_project(method="datum_field", max_links=2)
    datum = {"fields": [{"bytes": "00"}, {"int": 500_000}]}
    r = request("r", "alice", day(1, 1), datum=datum)
    open_ = execution(
        "open", day(1, 2), [r.outputs[0]], fee=300_000, outputs=[out(script=SCRIPT, tx=h("open", 64), ix=0)]
    )
    position = open_.outputs[0]
    close = tx(
        "close",
        day(1, 3),
        fee=300_000,
        inputs=[out("operator"), position],
        scripts=[FEED],
        metadata=TAG,
        outputs=[out(script=SCRIPT, tx=h("close", 64), ix=0)],
    )
    settle = tx(
        "settle",
        day(1, 4),
        fee=300_000,
        inputs=[out("operator"), close.outputs[0]],
        scripts=[FEED],
        metadata=TAG,
    )
    res = run(p, [r, open_, close, settle])
    got = {c.tx[:8]: c.lovelace for c in res.credits}
    assert got == {h("open", 8): 300_000, h("close", 8): 200_000}  # 500k prepaid in total
    assert "A4.7" in rules(res)  # third link is beyond the declared chain length


# --- regressions ---------------------------------------------------------------------


def test_operator_cannot_raise_the_cap_with_its_own_ada():  # A4.6 "the charge the request prepaid"
    p, collect = exec_project()
    r = request("r", "alice", day(1, 1))
    # operator puts 500 ADA in, pays a 2 ADA fee and sends its 498 ADA change to the collection address
    x = execution(
        "x",
        day(1, 2),
        [r.outputs[0]],
        fee=2_000_000,
        charge=498_000_000,
        collect=collect,
        operator_in=500_000_000,
        operator_back=0,
    )
    assert run(p, [r, x]).credits == []


def test_charge_never_exceeds_what_the_request_locked():  # A4.6
    p, collect = exec_project()
    r = request("r", "alice", day(1, 1))  # the request output holds 5 ADA
    x = execution(
        "x",
        day(1, 2),
        [r.outputs[0]],
        fee=9_000_000,
        charge=9_000_000,
        collect=collect,
        operator_in=20_000_000,
    )  # 9 ADA charge claimed, operator change covers only the fee
    assert [c.lovelace for c in run(p, [r, x]).credits] == [5_000_000]


def test_datum_charge_is_backed_by_value():  # A4.6, A4.7
    p, _ = exec_project(method="datum_field")
    r = request("r", "alice", day(1, 1), datum={"fields": [{"bytes": "00"}, {"int": 1_000_000_000}]})
    x = execution("x", day(1, 2), [r.outputs[0]], fee=50_000_000, operator_in=60_000_000)
    assert [c.lovelace for c in run(p, [r, x]).credits] == [5_000_000]  # what the request held


def test_profile_must_precede_the_window_and_dates_executions():  # A4.7
    late, collect = exec_project(declared=DELIVERY + timedelta(days=30))
    r = request("r", "alice", day(31))
    x = execution("x", day(31, 1), [r.outputs[0]], charge=300_000, collect=collect)
    res = run(late, [r, x])
    assert res.credits == [] and "A4.7" in rules(res)  # a request alone never counts


def test_excluded_request_does_not_seed_executions():  # §11.3
    p, collect = exec_project()
    r = request("r", "alice", day(1, 1))
    p.excluded_txs = {r.hash}
    x = execution("x", day(1, 2), [r.outputs[0]], charge=300_000, collect=collect)
    assert run(p, [r, x]).credits == []


def test_fee_met_from_a_contract_is_not_the_users():  # A4.1, §12.2
    vault = h("vault")
    dust = tx(
        "a",
        day(1),
        fee=5_000_000,
        inputs=[out("alice", lovelace=1_000_000), out(script=SCRIPT), out(script=vault, lovelace=10_000_000)],
        outputs=[out("alice", lovelace=1_000_000), out(script=vault, lovelace=5_000_000)],
    )
    res = run(P113, [dust])
    assert res.credits == [] and "A4.1" in rules(res)
    # a claim: the user takes their funds out of a contract and the fee comes out of them
    claim = tx(
        "b",
        day(1),
        fee=300_000,
        inputs=[out("bob", lovelace=1_000_000), out(script=SCRIPT, lovelace=50_000_000)],
        outputs=[out("bob", lovelace=50_700_000)],
    )
    assert [c.lovelace for c in run(P113, [claim]).credits] == [300_000]


def test_team_funding_is_seen_whatever_else_the_transaction_spends():  # A4.2, A4.5
    p = project(footprint=[entry("asset_policy", POLICY, "cip113")])
    token = {POLICY: {"aa": 1}}
    mixed = tx(
        "fund1",
        day(1, 1),
        inputs=[out("team", lovelace=600_000_000), out("bob", lovelace=1_000_000)],
        outputs=[out("bob", lovelace=500_000_000), out("team", lovelace=100_800_000)],
    )
    via_script = tx(
        "fund2",
        day(1, 1),
        inputs=[out("team", lovelace=600_000_000), out(script=h("any"))],
        outputs=[out("carol", lovelace=500_000_000), out("team", lovelace=104_800_000)],
    )
    many = tx(
        "fund3",
        day(1, 1),
        inputs=[out("team", lovelace=400_000_000)],
        outputs=[out("dave", lovelace=3_500_000, assets=token) for _ in range(100)],
    )
    use = [
        tx(f"use-{w}", day(2), inputs=[out(w, assets=token)], outputs=[out("zed", assets=token)])
        for w in ("bob", "carol", "dave")
    ]
    res = run(p, [mixed, via_script, many] + use)
    assert res.credits == []  # the airdrop itself is own-wallet paid (§5.2)
    team_funded = {r.tx for r in res.rejections if r.rule == "A4.2"}
    assert team_funded == {t.hash for t in use}


def test_funding_before_delivery_is_not_looked_for():  # A4.2, A1.4 boundary
    p = project(footprint=[entry("asset_policy", POLICY, "cip113")])
    token = {POLICY: {"aa": 1}}
    early = tx(
        "fund-bob",
        DELIVERY - timedelta(hours=1),
        inputs=[out("team")],
        outputs=[out("bob", lovelace=10_000_000)],
    )
    at = tx("fund-carol", DELIVERY, inputs=[out("team")], outputs=[out("carol", lovelace=10_000_000)])
    use = [
        tx(f"use-{w}", day(2), inputs=[out(w, assets=token)], outputs=[out("zed", assets=token)])
        for w in ("bob", "carol")
    ]
    res = run(p, [early, at] + use)
    assert [c.tx for c in res.credits] == [h("use-bob", 64)]
    assert {r.tx for r in res.rejections if r.rule == "A4.2"} == {h("use-carol", 64)}
    assert "s:" + h("bob") not in res.funded and "s:" + h("carol") in res.funded


def test_buying_from_the_team_is_not_funding():  # A4.2
    p = project(footprint=[entry("asset_policy", POLICY, "cip113")])
    token = {POLICY: {"aa": 1}}
    buy = tx(
        "buy",
        day(1, 1),
        inputs=[out("alice", lovelace=100_000_000), out("team", lovelace=2_000_000, assets=token)],
        outputs=[out("team", lovelace=99_800_000), out("alice", lovelace=2_000_000, assets=token)],
    )
    use = tx("use", day(2), inputs=[out("alice", assets=token)], outputs=[out("zed", assets=token)])
    assert [c.tx for c in run(p, [buy, use]).credits] == [h("use", 64)]


def test_tag_only_credits_survive_a_later_contract():  # §4.1 additions count from their day
    usd = {USDM: {"55": 10}}
    p = project(
        cats={"stablecoins": 600},
        footprint=[
            TAG_ENTRY,
            entry("asset_policy", USDM, "stablecoins", role="filter"),
            entry("script_hash", SCRIPT, "stablecoins", declared=day(20, 0)),
        ],
    )
    early = tx(
        "early", day(5), inputs=[out("alice", assets=usd)], outputs=[out("bob", assets=usd)], metadata=TAG
    )
    late = tx(
        "late", day(25), inputs=[out("alice", assets=usd)], outputs=[out("bob", assets=usd)], metadata=TAG
    )
    assert [c.tx for c in run(p, [early, late]).credits] == [h("early", 64)]


def test_message_tag_is_matched_exactly():  # §4.1, §5.1
    usd = {USDM: {"55": 10}}
    p = project(
        cats={"stablecoins": 600},
        footprint=[TAG_ENTRY, entry("asset_policy", USDM, "stablecoins", role="filter")],
    )

    def pay(name, msg):
        return tx(
            name,
            day(1),
            inputs=[out("alice", assets=usd)],
            outputs=[out("bob", assets=usd)],
            metadata={"674": {"msg": msg}},
        )

    txs = [
        pay("ok", ["order 7", "catalyst-pilot-2026:demo"]),
        pay("other", ["catalyst-pilot-2026:demo2"]),
        pay("sub", ["re: catalyst-pilot-2026:demo"]),
        pay("bare", ["demo"]),
    ]
    assert [c.tx for c in run(p, txs).credits] == [h("ok", 64)]


def test_chain_order_inside_a_block():  # A4.7, A4.2
    p, collect = exec_project()
    r = request("zz-request", "alice", day(1, 1))
    r = r.model_copy(update={"block_index": 0})
    x = execution("aa-exec", day(1, 1), [r.outputs[0]], charge=300_000, collect=collect, block_index=1)
    assert sorted([r.hash, x.hash])[0] == x.hash  # the execution's hash sorts first
    assert [c.via for c in run(p, [r, x]).credits] == ["execution"]

    q = project(footprint=[entry("script_hash", SCRIPT, "cip113")])
    use = tx("zz-use", day(1), block_index=0, inputs=[out("bob"), out(script=SCRIPT)])
    fund = tx(
        "aa-fund",
        day(1),
        block_index=1,
        inputs=[out("team", lovelace=20_000_000)],
        outputs=[out("bob", lovelace=10_000_000)],
    )
    assert [c.tx for c in run(q, [use, fund]).credits] == [use.hash]  # funding came after the use


# --- CIP-0113 holder funds at the standard contract (A4.1) -----------------------

BASE = h("plbase")  # the CIP-0113 programmable logic base: holders' tokens sit there under their stake key
TOKEN = {POLICY: {"aa": 10}}


def slot(wallet, lovelace=1_500_000, script=BASE, stake_script=False, **kw):
    """An output at a script with the holder's stake credential (base address, mainnet)."""
    o = out(wallet, script=script, lovelace=lovelace, **kw)
    stake = (ScriptHash if stake_script else VerificationKeyHash)(bytes.fromhex(o.stake))
    address = Address(ScriptHash(bytes.fromhex(o.pay)), stake).encode()
    return o.model_copy(update={"address": address})


def p113(base_declared=DECLARED, **kw):
    fp = [entry("asset_policy", POLICY, "cip113")]
    if base_declared:
        fp.append(entry("script_hash", BASE, "cip113", role="filter", declared=base_declared))
    return project(footprint=fp, **kw)


def transfer(name, sender="alice", when=None, sender_slot=None, fee=300_000):
    """sender moves tokens to bob, the fee paid from the ADA in the sender's slot only."""
    src = sender_slot or slot(sender, assets=TOKEN)
    return tx(
        name,
        when or day(1),
        fee=fee,
        inputs=[src],
        outputs=[
            slot("bob", 1_200_000, assets={POLICY: {"aa": 4}}),
            slot(
                sender,
                src.lovelace - 1_200_000 - fee,
                script=src.pay,
                stake_script=src.stake_script,
                assets={POLICY: {"aa": 6}},
            ),
        ],
    )


def test_holder_slot_at_declared_standard_contract_pays():  # A4.1
    res = run(p113(), [transfer("a")])
    assert credited(res) == {(h("a", 64)[:8], "cip113", "s:" + h("alice")): 300_000}


def test_holder_slot_needs_the_declared_contract():  # A4.1, §4.1
    for p, t in (
        (p113(base_declared=None), transfer("a")),
        (p113(), transfer("b", sender_slot=slot("alice", script=h("other"), assets=TOKEN))),
        (p113(base_declared=day(2, 0)), transfer("c")),
    ):
        res = run(p, [t])
        assert res.credits == [] and rules(res) == ["A4.1"]


def test_slot_under_a_script_stake_credential_never_pays():  # A4.1
    res = run(p113(), [transfer("a", sender_slot=slot("alice", stake_script=True, assets=TOKEN))])
    assert res.credits == [] and rules(res) == ["A4.1"]


def test_slot_without_an_address_never_pays():  # stake kind can't be read: treated as a script
    no_addr = slot("alice", assets=TOKEN).model_copy(update={"address": None})
    assert run(p113(), [transfer("a", sender_slot=no_addr)]).credits == []


def test_own_stake_key_slot_is_an_own_wallet():  # §5.2
    res = run(p113(), [transfer("a", sender="team")])
    assert res.credits == [] and rules(res) == ["§5.2"]


def test_team_topping_up_a_slot_is_funding():  # A4.2, A4.5
    top_up = tx(
        "fund",
        day(1, 1),
        inputs=[out("team", lovelace=100_000_000)],
        outputs=[slot("alice", 20_000_000), out("team", lovelace=79_800_000)],
    )
    with_token = tx(
        "mint",
        day(1, 2),
        inputs=[out("team", lovelace=100_000_000)],
        mint=TOKEN,
        outputs=[slot("carol", 3_000_000, assets=TOKEN), out("team", lovelace=96_800_000)],
    )
    res = run(p113(), [top_up, with_token, transfer("a", when=day(2)), transfer("c", "carol", when=day(2))])
    assert credited(res) == {
        (h("c", 64)[:8], "cip113", "s:" + h("carol")): 300_000
    }  # min-ADA with a token isn't funding
    assert [r.tx for r in res.rejections if r.rule == "A4.2"] == [h("a", 64)]


def test_pocket_and_slot_are_one_wallet():  # §6.1
    t = tx(
        "a",
        day(1),
        fee=300_000,
        inputs=[out("alice", lovelace=2_000_000), slot("alice", assets=TOKEN)],
        outputs=[slot("bob", 1_200_000, assets=TOKEN), out("alice", lovelace=2_000_000)],
    )
    assert credited(run(p113(), [t])) == {(h("a", 64)[:8], "cip113", "s:" + h("alice")): 300_000}


# --- identifier kinds and category rules not covered above ----------------------


def details(res):
    return sorted((r.rule, r.detail) for r in res.rejections)


def test_a_mint_under_the_declared_policy_runs_the_integration():  # §5.3 CIP-0113
    p = project(footprint=[entry("mint_policy", POLICY, "cip113")])
    token = {POLICY: {"01": 1}}
    change = out("alice", lovelace=4_800_000, assets=token)  # alice pays the 0.2 ADA fee
    minted = tx("m", day(1), inputs=[out("alice")], mint=token, outputs=[change])
    assert [c.wallet for c in run(p, [minted]).credits] == ["s:" + h("alice")]


def test_an_address_identifier_is_never_usage_by_itself():  # §5.1
    shop = Address(VerificationKeyHash(bytes.fromhex(h("shop")))).encode()
    p = project(footprint=[entry("address", shop, "cip113")])
    paid = tx(
        "a",
        day(1),
        inputs=[out("alice")],
        outputs=[Output(tx=h("a", 64), ix=0, address=shop, lovelace=4_800_000)],
    )
    assert run(p, [paid]).credits == []


def test_a_tag_alone_is_not_cip113_usage():  # §5.3, A6.5
    p = project(footprint=[TAG_ENTRY])
    res = run(p, [tx("a", day(1), inputs=[out("alice")], metadata=TAG)])
    assert res.credits == [] and details(res) == [
        ("§5.3", "no mint, transfer or rule update under the declared policy")
    ]


def test_a_cip170_integration_needs_an_attestation():  # §5.3
    # tagged, so the transaction is the project's and its rejection is listed
    p = project(cats={"cip170": 300}, footprint=[TAG_ENTRY, entry("script_hash", SCRIPT, "cip170")])
    res = run(p, [script_tx("a", "alice", metadata=TAG)])
    assert res.credits == [] and details(res) == [
        ("§5.3", "no valid attestation carrying the declared identifier")
    ]


def test_a_feed_declared_by_its_token_or_its_address_is_read_from_the_output_it_sits_in():  # A6.4
    feed_addr = Address(ScriptHash(bytes.fromhex(STORE))).encode()
    for feed in (
        entry("asset_policy", FEED, "oracles", role="feed"),
        entry("address", feed_addr, "oracles", role="feed"),
    ):
        p = project(cats={"oracles": 600}, footprint=[entry("script_hash", SCRIPT, "oracles"), feed])
        price = out(script=STORE, assets={FEED: {"": 1}}, tx=h("price", 64))
        reads = script_tx("reads", "alice", refs=[price])
        blind = script_tx("blind", "bob")
        res = run(p, [reads, blind])
        assert [c.wallet for c in res.credits] == ["s:" + h("alice")]
        assert details(res) == [("A6.4", "does not consume the declared feed")]


def test_nothing_counts_without_a_delivery():  # A1.4
    res = run(
        project(delivery=None, footprint=[entry("script_hash", SCRIPT, "cip113")]), [script_tx("a", "alice")]
    )
    assert (res.credits, res.rejections) == ([], [])


def test_an_execution_before_its_profile_was_declared_never_counts():  # A4.7
    p, collect = exec_project(declared=DELIVERY + timedelta(days=3))  # still before the window opens
    r = request("r", "alice", day(1, 1))
    early = execution("x", day(1, 2), [r.outputs[0]], charge=300_000, collect=collect)
    res = run(p, [r, early])
    assert res.credits == [] and ("A4.7", "before the execution profile was declared") in details(res)


def test_a_datum_charge_that_cannot_be_read_is_none():  # A4.6
    p, _ = exec_project(method="datum_field")
    r = request("r", "alice", day(1, 1), datum={"fields": [{"bytes": "00"}]})  # no charge at fields.1.int
    x = execution("x", day(1, 2), [r.outputs[0]])
    res = run(p, [r, x])
    assert res.credits == [] and ("A4.6", "no prepaid execution charge left to cover the fee") in details(res)
