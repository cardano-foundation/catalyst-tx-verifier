"""Eligibility (§5; Additional Guidelines 3, 4 and 6): which fees count at all, and for which wallet.

Step one of the §6.4 order. Input: a project's transactions as chain-neutral facts.
Output: credits (transaction, integration, wallet, lovelace) and a rejection per excluded
transaction naming the rule that excluded it.
"""

from __future__ import annotations

from datetime import datetime

from . import cip170
from .models.chain import Output, Tx
from .models.enums import Category, ChargeMethod, CreditSource, IdentifierKind, Role, Rule
from .models.measures import Credit, EligibilityResult, Reason, Request, Share
from .models.params import Params
from .models.project import ATTESTATION_KINDS, CONTRACT_KINDS, Charge, Entry, Project
from .money import split
from .schedule import build_schedule


# --- identifier matching -----------------------------------------------------


def has_tag(tx: Tx, project_id: str, params: Params) -> bool:
    """The registered message tag (§4.1): one whole element of the CIP-20 `msg` list equal to
    the program prefix followed by the project id. Exact match, never a substring."""
    record = tx.metadata.get(params.message_tag.label)
    msg = record.get("msg") if isinstance(record, dict) else None
    return isinstance(msg, list) and (params.message_tag.prefix + project_id) in msg


def _at(output: Output, entry: Entry) -> bool:
    """Is this output the kind of output the entry points at?"""
    if entry.kind == IdentifierKind.SCRIPT_HASH:
        return output.pay_script and output.pay == entry.value
    if entry.kind in (IdentifierKind.ASSET_POLICY, IdentifierKind.MINT_POLICY):
        return output.has_policy(entry.value, entry.asset_name)
    if entry.kind == IdentifierKind.ADDRESS:
        return output.address == entry.value or (entry.pay is not None and output.pay == entry.pay)
    return False


class Engine:
    def __init__(
        self,
        project: Project,
        params: Params,
        others: list | None = None,
        verdicts: dict | None = None,
        reencoded_metadata: bool = False,
    ):
        self.p = project
        self.params = params
        self.others = [o for o in (others or []) if o.slug != project.slug]
        self.verdicts = verdicts or {}
        self.reencoded_metadata = reencoded_metadata  # facts from a source in REENCODED_METADATA
        self.authority: dict = {}  # CIP-0170 signer -> its authority records, set by run()
        self._attested: dict = {}  # (tx, attestation entry) -> its cip170.check
        prof = project.profile
        window_open = None
        if project.delivery is not None:
            window_open = params.epoch_start(build_schedule(project.delivery, params).window_first)
        # A4.7: the execution profile must be declared before the window opens
        self.profile_active = bool(prof and window_open and prof.declared_at <= window_open)

    # §5.1 "actually runs your integration"
    def _runs_entry(self, tx: Tx, e: Entry) -> bool:
        if e.kind == IdentifierKind.SCRIPT_HASH:
            return e.value in tx.executed_scripts
        if e.kind == IdentifierKind.MINT_POLICY:
            return e.value in tx.mint
        if e.kind == IdentifierKind.ASSET_POLICY:
            return tx.moves_policy(e.value, e.asset_name)
        if e.kind in ATTESTATION_KINDS:
            return bool(self._attests(tx, e)[0])
        if e.kind == IdentifierKind.MESSAGE_TAG:
            return has_tag(tx, e.value, self.params)
        return False  # an address alone is never usage (§5.1)

    def _attests(self, tx: Tx, e: Entry) -> tuple:
        """cip170.check of tx against one attestation entry, worked out once."""
        key = (tx.hash, e.kind, e.value, e.credential_schema, e.attested_label)
        if key not in self._attested:
            identity = self.params.identity
            self._attested[key] = cip170.check(
                tx,
                e,
                identity.metadata_label,
                self.authority,
                identity.enforce_attestation_verification,
                self.verdicts,
                self.reencoded_metadata,
            )
        return self._attested[key]

    def _attestation_flaw(self, project: Project, tx: Tx) -> Reason | None:
        """§5.3: why the transaction's attestation satisfies no entry. Named for the project's own
        records and for tagged transactions; the network's other label-170 records are not its."""
        entries = [
            e
            for e in project.entries(Category.CIP170, Role.IDENTIFIER, tx.time)
            if e.kind in ATTESTATION_KINDS
        ]
        tagged = self._tagged(project, tx)
        for _, why, ours in sorted((self._attests(tx, e) for e in entries), key=lambda c: not c[2]):
            if why and (ours or tagged):
                return Reason(rule=Rule.CATEGORY, detail=f"attestation does not count: {why}", reason=why)
        return None

    def _tagged(self, project: Project, tx: Tx) -> bool:
        return any(
            e.kind == IdentifierKind.MESSAGE_TAG and e.active(tx.time) and has_tag(tx, e.value, self.params)
            for e in project.footprint
        )

    def _feed_direct(self, project: Project, cat: str, tx: Tx, when: datetime) -> bool:
        for e in project.entries(cat, Role.FEED, when):
            if e.kind == IdentifierKind.SCRIPT_HASH and e.value in tx.executed_scripts:
                return True
            if e.kind in (IdentifierKind.ASSET_POLICY, IdentifierKind.ADDRESS) and any(
                _at(o, e) for o in tx.reference_inputs + tx.inputs
            ):
                return True
        return False

    def _hit(self, project: Project, cat: str, tx: Tx) -> set:
        """The kinds of the integration's own identifiers that run in tx."""
        own = project.entries(cat, Role.IDENTIFIER, tx.time)
        hit = {e.kind for e in own if e.kind in CONTRACT_KINDS and self._runs_entry(tx, e)}
        # §4.1: an identifier counts from its declaration day, so whether the integration has a
        # contract is judged on the identifiers declared at the time of the transaction.
        # Where no smart contract exists, the tag is the primary identifier.
        if not hit and not ({e.kind for e in own} & CONTRACT_KINDS) and self._tagged(project, tx):
            hit = {IdentifierKind.MESSAGE_TAG}
        return hit

    def _reads_feed(self, project: Project, cat: str, tx: Tx, index: dict) -> bool:
        """A6.4: consumes the declared feed directly, or a stored price written from it."""
        if self._feed_direct(project, cat, tx, tx.time):
            return True
        stored = project.entries(cat, Role.STORED_PRICE, tx.time)
        read = [o for o in tx.reference_inputs + tx.inputs if any(_at(o, e) for e in stored)]
        return any(o.tx in index and self._feed_direct(project, cat, index[o.tx], tx.time) for o in read)

    def runs(self, project: Project, cat: str, tx: Tx, index: dict) -> Reason | None:
        """Does tx run this integration of this project? None when it does, else why not."""
        hit = self._hit(project, cat, tx)
        if (
            cat == Category.CIP170
            and not hit & ATTESTATION_KINDS
            and (flaw := self._attestation_flaw(project, tx))
        ):
            return flaw
        if not hit:
            return Reason(rule=Rule.USAGE, detail="no declared identifier runs in the transaction")
        if cat == Category.STABLECOINS:  # A6.3, A6.6
            filters = [
                e for e in project.entries(cat, Role.FILTER, tx.time) if e.kind == IdentifierKind.ASSET_POLICY
            ]
            if not any(tx.moves_policy(e.value, e.asset_name) for e in filters):
                return Reason(rule=Rule.STABLECOIN, detail="does not move the verified stablecoin")
        if cat == Category.ORACLES and not self._reads_feed(project, cat, tx, index):
            return Reason(rule=Rule.FEED, detail="does not consume the declared feed")
        if cat == Category.CIP170 and not hit & ATTESTATION_KINDS:  # §5.3
            return Reason(rule=Rule.CATEGORY, detail="no valid attestation carrying the declared identifier")
        if cat == Category.CIP113 and hit == {IdentifierKind.MESSAGE_TAG}:  # §5.3, A6.5
            return Reason(
                rule=Rule.CATEGORY, detail="no mint, transfer or rule update under the declared policy"
            )
        return None

    # --- paying wallets (A4.1) ------------------------------------------------
    def _held(self, o: Output, when: datetime) -> bool:
        """A wallet's own funds (A4.1 "whose funds it spends"): key-locked, or at a declared CIP-0113
        standard contract (a filter script_hash) under a key stake credential, which only that
        key can spend."""
        if not o.pay_script:
            return True
        return (
            bool(o.stake)
            and not o.stake_script
            and any(
                e.kind == IdentifierKind.SCRIPT_HASH and e.value == o.pay
                for e in self.p.entries(Category.CIP113, Role.FILTER, when)
            )
        )

    def payers(self, tx: Tx) -> list[Output]:
        """One input per distinct wallet whose funds the transaction spends."""
        seen, out = set(), []
        for o in tx.inputs:
            if not self._held(o, tx.time) or o.wallet is None or o.wallet in seen:
                continue
            seen.add(o.wallet)
            out.append(o)
        return sorted(out, key=lambda o: o.wallet or "")  # every one has a wallet: see above

    @staticmethod
    def _is(keys: set, output: Output) -> bool:
        return bool(output.wallet_keys & keys)

    def _funding(self, txs: list) -> dict:
        """A4.2 / A4.5: wallets the team sent ADA to, with the chain position of the first transfer.

        In any transaction where own wallets spend more than they get back plus the fee, every
        external wallet that ends up with more ADA than it put in has been funded by the team,
        whatever else the transaction spends. A4.5: the minimum ADA travelling with a footprint
        token is not funding, up to the cap, once per recipient per transaction. Funding before
        Milestone 1 delivery is not looked for, on the A1.4 boundary."""
        own_policies = {
            e.value
            for e in self.p.footprint
            if e.role == Role.IDENTIFIER
            and e.kind in (IdentifierKind.ASSET_POLICY, IdentifierKind.MINT_POLICY)
        }
        funded: dict = {}
        for tx in txs:
            if not tx.valid or tx.time < self.p.delivery:
                continue
            held = lambda o, t=tx.time: self._held(o, t)  # noqa: E731
            spent, received = tx.lovelace_by_wallet(held)
            own_wallets = {
                o.wallet for o in tx.inputs + tx.outputs if held(o) and o.wallet and self._is(self.p.own, o)
            }
            surplus = (
                sum(spent.get(w, 0) for w in own_wallets)
                - sum(received.get(w, 0) for w in own_wallets)
                - tx.fee
            )
            if surplus <= 0:
                continue
            for wallet in sorted(set(received) - own_wallets):
                allowance = 0
                if any(
                    o.wallet == wallet and held(o) and any(p in own_policies for p in o.assets)
                    for o in tx.outputs
                ):
                    allowance = self.params.funding.token_min_lovelace_cap
                if received[wallet] - spent.get(wallet, 0) > allowance:
                    for key in (wallet, self.p.group_of(wallet)):
                        if key not in funded or tx.order < funded[key]:
                            funded[key] = tx.order
        return funded

    # --- main pass --------------------------------------------------------------
    def run(self, txs: list) -> EligibilityResult:
        by_hash = {t.hash: t for t in txs}
        if self.p.delivery is None:
            return EligibilityResult()
        ordered = sorted(by_hash.values(), key=lambda t: t.order)  # chain order
        if Category.CIP170 in self.p.integrations or any(
            Category.CIP170 in o.integrations for o in self.others
        ):
            # authority may be older than Milestone 1 delivery: every record in the facts is read.
            # Limit: another project's records from before its delivery are only in its own facts,
            # so a shared attestation (A6.8) that rests on one of them is not seen here.
            self.authority = cip170.timeline(ordered, self.params.identity.metadata_label)
        res = EligibilityResult(funded=self._funding(ordered))
        self.origins: dict[str, Request] = {}  # by request id
        self.carried: dict = {}  # output ref -> (frozenset of request ids, links so far)
        for tx in ordered:
            if tx.time >= self.p.delivery:  # A1.4 nothing before Milestone 1 delivery counts
                self._one(tx, by_hash, res)
        res.signers = self._signers(ordered)
        return res

    def _signers(self, txs: list) -> dict:
        """The project's CIP-0170 signers: their authority records, and their attestations that
        passed the on-chain checks, whoever paid for them."""
        entries = [e for e in self.p.footprint if e.kind in ATTESTATION_KINDS]
        out = {}
        for signer, events in self.authority.items():
            if any(cip170.ours(signer, self.authority, e) for e in entries):
                out[signer] = {
                    "credentials": sorted({a.credential for a in events if a.credential}),
                    "auth_begin": [a.tx for a in events if a.begin],
                    "auth_end": [a.tx for a in events if not a.begin],
                    "attestations": [],
                }
        for tx in txs:
            if tx.valid and tx.time >= self.p.delivery:
                for e in entries:
                    for signer in self._attests(tx, e)[0] if e.active(tx.time) else ():
                        if signer in out and tx.hash not in out[signer]["attestations"]:
                            out[signer]["attestations"].append(tx.hash)
        return out

    def _one(self, tx: Tx, by_hash: dict, res: EligibilityResult) -> None:
        tagged = self._tagged(self.p, tx)
        if tagged:
            res.tagged.add(tx.hash)
        if not tx.valid:
            res.reject(tx, None, Reason(rule=Rule.USAGE, detail="failed script validation: nothing ran"))
            return
        failed = {cat: self.runs(self.p, cat, tx, by_hash) for cat in self.p.integrations}
        if None in failed.values():
            res.identified.add(tx.hash)
        shares, reason = self._shares(tx, tagged, by_hash, res)
        for cat, why in failed.items():
            if why is None or (tagged and why.rule != Rule.USAGE):
                res.ran.setdefault(cat, set()).add(tx.hash)
            self._credit(tx, cat, why, tagged, reason, shares, res)

    def _shares(
        self, tx: Tx, tagged: bool, by_hash: dict, res: EligibilityResult
    ) -> tuple[list[Share], Reason | None]:
        """Who the fee counts for, and the reason it doesn't, if any."""
        p = self.p
        # A6.8: a payer on the own-wallet list of any project the transaction runs
        own = set(p.own)
        for other in self.others:
            if any(self.runs(other, c, tx, by_hash) is None for c in other.integrations):
                own |= other.own
        payers = self.payers(tx)
        own_payers = [o for o in payers if self._is(own, o)]
        if tx.hash in p.excluded_txs:
            return [], Reason(rule=Rule.RULING, detail="transaction excluded by ruling")
        if not payers:
            return [], Reason(
                rule=Rule.PAYING_WALLET, detail="no paying wallet: every input is script-locked"
            )
        if not own_payers:
            shares, reason = self._paid(tx, payers, res)
            self._register_request(tx, tagged, payers, shares)
            return shares, reason
        if p.profile and len(own_payers) == len(payers) and all(self._is(p.operators, o) for o in own_payers):
            return self._execution(tx, tagged)
        return [], Reason(rule=Rule.OWN_WALLET, detail="paid from a declared own wallet")

    def _paid(self, tx: Tx, payers: list, res: EligibilityResult) -> tuple[list[Share], Reason | None]:
        """A4.1: the fee is paid by the wallets whose funds the transaction spends. The paying
        wallets cover it from what they put in, or from what they take out (a claim or a
        withdrawal); any part met from elsewhere (a contract topping up the fee) is not theirs."""
        p = self.p
        spent, received = tx.lovelace_by_wallet(lambda o: self._held(o, tx.time))
        put_in = sum(max(0, spent.get(o.wallet, 0) - received.get(o.wallet, 0)) for o in payers)
        taken = sum(max(0, received.get(o.wallet, 0) - spent.get(o.wallet, 0)) for o in payers)
        covered = min(tx.fee, put_in + taken)
        shares = []
        for o, share in zip(payers, split(covered, [1] * len(payers))):  # A4.1 shared equally
            group = p.group_of(o.wallet)
            since = min((res.funded[k] for k in (o.wallet, group) if k in res.funded), default=None)
            if (o.wallet_keys | {group}) & p.excluded_wallets:
                res.reject(
                    tx, None, Reason(rule=Rule.RULING, detail=f"wallet excluded by ruling: {o.wallet}")
                )
            elif since is not None and since < tx.order:
                res.reject(tx, None, Reason(rule=Rule.TEAM_FUNDED, detail=f"team-funded wallet: {o.wallet}"))
            elif covered:
                shares.append(Share(wallet=group, lovelace=share, via=CreditSource.PAID))
        if covered:
            return shares, None
        return shares, Reason(rule=Rule.PAYING_WALLET, detail="fee not met by the paying wallets")

    def _credit(
        self,
        tx: Tx,
        cat: Category,
        failed: Reason | None,
        tagged: bool,
        reason: Reason | None,
        shares: list[Share],
        res: EligibilityResult,
    ) -> None:
        """One integration's outcome for tx: credits, or the rejection that stops them."""
        if failed:
            # untagged, a transaction that fails a section of the Standard is not reported
            if tagged or failed.rule in (Rule.STABLECOIN, Rule.FEED) or failed.reason:
                res.reject(tx, cat, failed)
            return
        if any(i.covers(tx.time, cat) for i in self.p.excluded_intervals):
            res.reject(
                tx, cat, Reason(rule=Rule.REWARD, detail="reward for transacting live on the footprint")
            )
            return
        if reason:
            res.reject(tx, cat, reason)
        res.credits.extend(
            Credit(tx=tx.hash, integration=cat, time=tx.time, wallet=s.wallet, lovelace=s.lovelace, via=s.via)
            for s in shares
            if s.lovelace > 0
        )

    # --- A4.6 / A4.7 execution on a user's request ----------------------------
    def _register_request(self, tx, tagged, payers, shares):
        """A request: signed and paid by one external wallet, tagged, creating an output at a
        declared request contract."""
        prof = self.p.profile
        if not self.profile_active or tx.time < prof.declared_at:
            return
        if not tagged or len(payers) != 1 or len(shares) != 1:
            return
        for o in tx.outputs:
            if o.pay_script and o.pay in prof.request_scripts:
                cap = 0
                if prof.charge.method == ChargeMethod.DATUM_FIELD:
                    # the charge the request prepaid: what its datum says, never more than it holds
                    cap = min(_datum_int(o.datum, prof.charge.datum_path), o.lovelace)
                self.origins[o.ref] = Request(wallet=shares[0].wallet, cap=cap)
                self.carried[o.ref] = (frozenset([o.ref]), 0)

    def _not_an_execution(self, tx, tagged, spent) -> Reason | None:
        prof = self.p.profile
        if prof is None or not self.profile_active:
            return Reason(
                rule=Rule.EXECUTION_PROFILE, detail="execution profile not declared before the window opened"
            )
        if tx.time < prof.declared_at:
            return Reason(rule=Rule.EXECUTION_PROFILE, detail="before the execution profile was declared")
        if not spent:
            return Reason(rule=Rule.EXECUTION, detail="operator-paid without spending a user's request")
        if not tagged:
            return Reason(rule=Rule.EXECUTION_PROFILE, detail="execution does not carry the message tag")
        if max(n for _, n in spent) + 1 > prof.max_chain_length:
            return Reason(rule=Rule.EXECUTION_PROFILE, detail="beyond the declared maximum chain length")
        return None

    def _collected(self, tx, charge: Charge) -> int:
        """Only value that leaves the user's requests counts as the charge. Whatever own wallets
        put in beyond their change and the fee is assumed to reach the collection address
        first, so the operator can never raise the cap with its own ADA."""
        collection = charge.collection_creds
        mine = lambda o: self._held(o, tx.time) and self._is(self.p.own, o)  # noqa: E731
        coll = sum(o.lovelace for o in tx.outputs if o.pay in collection)
        own_in = sum(o.lovelace for o in tx.inputs if mine(o))
        own_back = sum(o.lovelace for o in tx.outputs if mine(o) and o.pay not in collection)
        leftover = max(0, own_in - own_back - tx.fee)
        locked = sum(o.lovelace for o in tx.inputs if o.ref in self.carried)
        return min(locked, max(0, coll - leftover))

    def _execution(self, tx, tagged):
        prof = self.p.profile
        spent = [self.carried[o.ref] for o in tx.inputs if o.ref in self.carried]
        if reason := self._not_an_execution(tx, tagged, spent):
            return [], reason
        links = max(n for _, n in spent) + 1
        ids = sorted(set().union(*(s for s, _ in spent)))
        if prof.charge.method == ChargeMethod.COLLECTION_ADDRESS:
            for rid, part in zip(
                ids, split(self._collected(tx, prof.charge), [1] * len(ids))
            ):  # shared by its requests
                self.origins[rid].cap += part
        shares = []
        for rid, each in zip(ids, split(tx.fee, [1] * len(ids))):  # a batch's fee is shared equally
            o = self.origins[rid]
            allowed = max(0, min(each, o.cap - o.attributed))
            o.attributed += allowed  # never beyond the prepaid execution charge
            shares.append(Share(wallet=o.wallet, lovelace=allowed, via=CreditSource.EXECUTION))
        for out in tx.outputs:  # chained steps spend the previous step's output
            if out.pay_script and out.pay in (prof.request_scripts | prof.chain_scripts):
                self.carried[out.ref] = (frozenset(ids), links)
        if not any(s.lovelace > 0 for s in shares):
            return [], Reason(rule=Rule.EXECUTION, detail="no prepaid execution charge left to cover the fee")
        return shares, None


def _datum_int(datum, path: tuple) -> int:
    """Integer at a dotted path of an inline datum's JSON (list indices are numbers)."""
    cur = datum
    try:
        for step in path:
            cur = cur[int(step)] if isinstance(cur, list) else cur[step]
        return max(0, int(cur))
    except (KeyError, IndexError, TypeError, ValueError):
        return 0
