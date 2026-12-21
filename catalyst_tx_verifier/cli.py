"""Command line.

validate   check parameters and every project declaration; print floors, minimums, schedules
schedule   the schedule and epoch floors a Milestone 1 delivery date gives
extract    read chain data (db-sync or Yaci) into a facts file
count      apply the Standard to a facts file; write one result per project and the ranking
cohort     save the funded cohort the platform lists
export     one public leaderboard file from a full count's results and the cohort, for publication
publish    send the leaderboard file to the platform
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

import typer

from . import __version__, leaderboard, phoenix
from .cip170 import load_verdicts
from .models.base import ConfigError, parse_time, validated
from .models.params import Params
from .models.results import Cohort, Leaderboard, Manifest, Written
from .money import ada
from .pipeline import count_project, network_denominator, rank_cohort
from .registry import load_params, load_projects
from .schedule import build_schedule, epoch_floors
from .sources.base import REENCODED_METADATA, SourceError, extract, read_facts, write_facts

TOOL = Path(__file__).resolve().parents[1]
STAMP = Path(__file__).with_name(
    "COMMIT"
)  # written into the installed package by the image build; never in a checkout
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?(?:-dirty)?")  # SHA-1 or SHA-256, as git prints it
SERVICE = "catalyst-tx-verifier"

log = logging.getLogger(f"{__package__}.cli")  # not __name__: that is "__main__" under `python -m`
# a command's result lines: shown without --progress too, in the same format as the progress
report = logging.getLogger(f"{__package__}.cli.report")
# standard tracebacks: the pretty ones can print local variables
app = typer.Typer(
    add_completion=False,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


class JsonFormatter(logging.Formatter):
    """One JSON object per line (NDJSON, for Grafana Loki): time, level, message and the `extra` fields."""

    _RECORD = {*vars(logging.makeLogRecord({})), "message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        fields = {k: v for k, v in vars(record).items() if k not in self._RECORD and v is not None}
        ts = datetime.fromtimestamp(record.created, timezone.utc)
        doc = {
            "ts": ts.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "level": record.levelname.lower(),
            "service": SERVICE,
            "msg": record.getMessage(),
            **fields,
        }
        return json.dumps(doc, sort_keys=True, default=str)


def configure_logging(progress: bool = False, fmt: str = "text") -> None:
    """Progress is the tool's INFO log: hidden unless asked for, then on stdout, flushed line by line.
    The result lines (`report`) and warnings always show, so with "json" every line on stdout is JSON."""
    handler = logging.StreamHandler(sys.stdout)
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    package = logging.getLogger(__package__)
    package.handlers = [handler]
    package.setLevel(logging.INFO if progress else logging.WARNING)
    report.setLevel(logging.INFO)


def _code_sha() -> str:
    """The commit that ran, marked "-dirty" when the tool's files differ from it: from git when the
    tool runs from a checkout, else the stamp the image build wrote (an image has no git)."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, cwd=TOOL
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain", "--", "."], capture_output=True, text=True, check=True, cwd=TOOL
        ).stdout.strip()
        return sha + ("-dirty" if status else "")
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    stamp = STAMP.read_text(encoding="utf-8", errors="replace").strip() if STAMP.is_file() else ""
    return stamp if SHA.fullmatch(stamp) else "unknown"


def _load(ctx: typer.Context) -> tuple[Params, dict]:
    params_path, projects, rulings = ctx.obj
    params = load_params(params_path)
    return params, load_projects(projects, params, rulings)


def _pick(projects: dict, slug: str | None) -> dict:
    if not slug:
        return projects
    if slug not in projects:
        raise ConfigError(f"unknown project '{slug}'")
    return {slug: projects[slug]}


def _write(path: Path, doc: Written, public: bool = False) -> None:
    path.write_text(doc.text(public), encoding="utf-8")


@app.callback()
def registry(
    ctx: typer.Context,
    params: Annotated[Path, typer.Option(exists=True, dir_okay=False, help="parameter set")] = TOOL
    / "params"
    / "example.yaml",
    projects: Annotated[
        Path, typer.Option(exists=True, file_okay=False, help="project registry directory")
    ] = TOOL / "projects",
    rulings: Annotated[
        Path, typer.Option(exists=True, file_okay=False, help="confirmed review outcomes")
    ] = TOOL / "rulings",
) -> None:
    """Counting tool of the Catalyst Pilot: applies the Proof of Adoption & Standard to public chain data."""
    ctx.obj = (params, projects, rulings)


@app.command("validate")
def cmd_validate(ctx: typer.Context) -> None:
    """Check parameters and every project declaration; print floors, minimums, schedules."""
    params, projects = _load(ctx)
    print(f"params {params.version}  sha256 {params.content_hash()[:12]}")
    for p in projects.values():
        when = p.delivery.strftime("%Y-%m-%d") if p.delivery else "not delivered"
        window = ""
        if p.delivery:
            s = build_schedule(p.delivery, params)
            window = (
                "  DEADLINE MISSED"
                if s.missed_deadline
                else (
                    f"  window {s.window_first}-{s.window_last} ({s.window_epochs} epochs, allowance {s.allowance})"
                )
            )
        print(f"\n{p.slug}  award {p.award_ada:,}  M1 {when}{window}")
        for cat, i in p.integrations.items():
            n = sum(1 for e in p.footprint if e.integration in (None, cat))
            print(
                f"  {cat:<12} target {i.target_ada:>5}  floor {i.floor_ada:>4}  wallets {i.wallet_minimum:>3}  "
                f"{params.band(cat, p.award_ada, i.target_ada):<15} footprint entries {n}"
            )
        print(
            f"  own wallets {len(p.own)} (operators {len(p.operators)})"
            f"{'  execution profile' if p.profile else ''}"
        )
    print(f"\n{len(projects)} project(s) OK")


def _iso_time(value: str) -> str:
    try:
        parse_time(value)
    except ValueError as err:
        raise typer.BadParameter(str(err)) from err
    return value  # as typed: the schedule prints it back


@app.command("schedule")
def cmd_schedule(
    ctx: typer.Context,
    project: Annotated[str, typer.Option(help="project slug")],
    delivery: Annotated[
        str, typer.Option(callback=_iso_time, help="Milestone 1 delivery, ISO date or datetime (UTC)")
    ],
) -> None:
    """The schedule and epoch floors a Milestone 1 delivery date gives."""
    params, projects = _load(ctx)
    p = _pick(projects, project)[project]
    s = build_schedule(parse_time(delivery), params)
    if s.missed_deadline:
        print(
            f"{delivery}: after the Milestone 1 deadline {params.program.m1_deadline}; the window never opens (§4.2)"
        )
        return
    print(
        f"delivery {delivery} (epoch {s.delivery_epoch}); entry epoch ends {params.epoch_start(s.window_first):%Y-%m-%d %H:%M:%S} UTC"
    )
    print(
        f"window epochs {s.window_first}-{s.window_last} ({s.window_epochs}), allowance {s.allowance} miss(es)"
    )
    for cat, i in p.integrations.items():
        print(f"\n{cat}: target {i.target_ada} ADA, floor {i.floor_ada} ADA, {i.wallet_minimum} wallets")
        for epoch, floor in epoch_floors(i.target_ada, s, params).items():
            print(f"  epoch {epoch}  from {params.epoch_start(epoch):%Y-%m-%d}  floor {ada(floor)} ADA")


def _source(source: str, url: str | None, statement_timeout: int, http_timeout: int):
    if source == "dbsync":
        from .sources.dbsync import DbSyncSource

        log.info("extract: connecting to db-sync…", extra={"event": "dbsync_connect"})
        connected = DbSyncSource(statement_timeout_s=statement_timeout)
        log.info("extract: connected", extra={"event": "dbsync_connected"})
        return connected
    from .sources.yaci import YaciSource

    log.info(
        f"extract: using Yaci/Blockfrost at {url or '(YACI_URL)'}",
        extra={"event": "yaci_connect", "url": url or ""},
    )
    return YaciSource(url, timeout_s=http_timeout)


@app.command("extract")
def cmd_extract(
    ctx: typer.Context,
    source: Annotated[Literal["dbsync", "yaci"], typer.Option(help="chain backend")],
    out: Annotated[str, typer.Option(help="the facts file to write")],
    project: Annotated[str | None, typer.Option(help="one project (default: all delivered projects)")] = None,
    url: Annotated[
        str | None, typer.Option(help="Yaci Store Blockfrost-compatible base URL (or YACI_URL)")
    ] = None,
    statement_timeout: Annotated[int, typer.Option(min=1, help="db-sync, seconds per statement")] = 120,
    http_timeout: Annotated[int, typer.Option(min=1, help="Yaci, seconds per HTTP request")] = 30,
    until_block: Annotated[
        int | None,
        typer.Option(
            "--until", min=0, help="end at this block, not the chain tip: rebuilds an earlier facts file"
        ),
    ] = None,
    progress: Annotated[
        bool, typer.Option("--progress", help="print flushed progress while discovering and fetching")
    ] = False,
    log_format: Annotated[
        Literal["text", "json"],
        typer.Option(help="text lines, or NDJSON for Grafana Loki: then every line on stdout is JSON"),
    ] = "text",
) -> None:
    """Read chain data (db-sync or Yaci) into a facts file."""
    configure_logging(progress, log_format)
    params, projects = _load(ctx)
    chosen = {s: p for s, p in _pick(projects, project).items() if p.delivery}
    if not chosen:
        report.info(
            "no project with a Milestone 1 delivery date: nothing to extract",
            extra={"event": "nothing_to_extract"},
        )
        return
    log.info(
        f"extract: {len(chosen)} project(s) via {source} (network {params.network})",
        extra={
            "event": "extract_start",
            "project_count": len(chosen),
            "source": source,
            "network": params.network,
        },
    )
    chain = _source(source, url, statement_timeout, http_timeout)
    log.info("extract: reading chain tip…", extra={"event": "tip_read"})
    tip = chain.tip() if until_block is None else chain.block(until_block)
    until = parse_time(tip["time"])
    log.info(
        f"extract: tip block {tip['block_no']} at {tip['time']}",
        extra={"event": "tip", "block_no": tip["block_no"], "tip_time": tip["time"]},
    )
    facts = {}
    for slug, p in chosen.items():
        facts[slug] = extract(chain, p, params, until)
        report.info(
            f"{slug}: {len(facts[slug])} transaction(s)",
            extra={"event": "project_done", "slug": slug, "tx_count": len(facts[slug])},
        )
    # §11.1.8: complete UTC days, far enough back for the context averages and for a trailing
    # average on every day from the earliest delivery
    last = until.date() - timedelta(days=1)
    back = max([params.network_denominator.days, *params.network_denominator.context_days])
    first = min(
        last - timedelta(days=back - 1),
        min(p.delivery.date() for p in chosen.values()) - timedelta(days=params.network_denominator.days),
    )
    try:
        log.info(
            f"extract: loading network fees {first} → {last}…",
            extra={"event": "network_fees_start", "first": str(first), "last": str(last)},
        )
        network_fees = chain.network_fees(first, last)
        report.info(
            f"network fees: {len(network_fees)} day(s), {first} to {last}",
            extra={
                "event": "network_fees_done",
                "days": len(network_fees),
                "first": str(first),
                "last": str(last),
            },
        )
    except NotImplementedError:
        network_fees = None
        report.info(
            f"network fees: not available from {chain.name}; the network denominator stays empty",
            extra={"event": "network_fees_unavailable", "source": chain.name},
        )
    log.info(f"extract: writing {out}…", extra={"event": "write_facts", "path": out})
    write_facts(Path(out), chain.name, tip, facts, network=params.network, network_fees=network_fees)
    report.info(
        f"facts written to {out} (tip block {tip['block_no']}, {tip['time']})",
        extra={"event": "facts_written", "path": out, "block_no": tip["block_no"], "tip_time": tip["time"]},
    )


@app.command("count")
def cmd_count(
    ctx: typer.Context,
    facts: Annotated[Path, typer.Option(exists=True, dir_okay=False, help="the facts file `extract` wrote")],
    project: Annotated[
        str | None, typer.Option(help="one project (default: all, plus the bonus ranking)")
    ] = None,
    out: Annotated[Path, typer.Option(help="directory for the results")] = Path("artifacts"),
    attestation_verdicts: Annotated[
        Path | None,
        typer.Option(exists=True, dir_okay=False, help="JSON {tx_hash: {signer AID: true|false}}"),
    ] = None,
    enforce_attestation_verification: Annotated[
        bool | None, typer.Option(help="override the parameter set (default there: false)")
    ] = None,
) -> None:
    """Apply the Standard to a facts file; write one result per project and the ranking."""
    params, projects = _load(ctx)
    if enforce_attestation_verification is not None:
        identity = {
            **params.raw["identity"],
            "enforce_attestation_verification": enforce_attestation_verification,
        }
        params = Params(**{**params.raw, "identity": identity})
    verdicts = load_verdicts(attestation_verdicts)
    if params.identity.enforce_attestation_verification and not verdicts:
        raise ConfigError("attestation verification is enforced: pass --attestation-verdicts")
    txs, tip_time, tip, facts_hash, network_fees, source = read_facts(facts)
    reencoded = source in REENCODED_METADATA
    out.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(
        tool_version=__version__,
        code_sha=_code_sha(),
        params_version=params.version,
        params_sha256=params.content_hash(),
        facts_sha256=facts_hash,
        tip=tip,
        enforce_attestation_verification=params.identity.enforce_attestation_verification,
    )
    counted = []
    for slug, p in _pick(projects, project).items():
        r = count_project(
            p, txs.get(slug, []), params, tip_time, list(projects.values()), verdicts, network_fees, reencoded
        )
        counted.append(r)
        _write(
            out / f"{slug}.json",
            r.model_copy(update={"manifest": manifest.model_copy(update={"project_sha256": p.raw_hash})}),
        )
        line = f"{slug:<28} {r.status}"
        if r.adoption and r.combined and r.kicker:  # count_project sets all three, or none
            line += (
                f"  counted {r.combined.counted_fees_ada} ADA  adoption {r.adoption.payment_ada} ADA"
                f"  kicker {r.kicker.payment_ada} ADA"
            )
        if r.identity and not params.identity.enforce_attestation_verification:
            line += f"  identity provisional (signatures not verified, {len(r.identity.signers)} signer(s))"
        if r.identity and reencoded:
            line += f"  digests unverifiable: {source} re-encodes metadata"
        print(line)
    if not project:
        cohort = rank_cohort(counted, params).model_copy(
            update={
                "manifest": manifest,
                "network_denominator": network_denominator(network_fees, tip_time, params),
            }
        )
        _write(out / "_cohort.json", cohort)
        print(f"bonus: {len(cohort.winners)} winner(s) of {cohort.winner_slots} slot(s)")
    print(f"results written to {out}/")


@app.command("cohort")
def cmd_cohort(out: Annotated[Path, typer.Option(help="the cohort file to write")]) -> None:
    """Save the funded cohort the platform lists (PHOENIX_URL, PHOENIX_CAMPAIGN_ID)."""
    blob = phoenix.fetch_cohort()
    funded = phoenix.parse_cohort(blob, "the platform's answer")  # never save what export could not read
    out.write_bytes(blob)  # as served: export records its hash
    print(f"cohort written to {out} ({len(funded)} project(s))")


@app.command("export")
def cmd_export(
    out: Annotated[Path, typer.Option(help="the leaderboard file to write")],
    cohort: Annotated[Path, typer.Option(exists=True, dir_okay=False, help="the cohort file `cohort` saved")],
    results: Annotated[Path, typer.Option(help="the count's output directory")] = Path("artifacts"),
) -> None:
    """One public leaderboard file from a full count's results and the cohort, for publication."""
    cohort_path = results / "_cohort.json"
    if not cohort_path.exists():
        raise ConfigError(f"{cohort_path} missing: export needs a full count (no --project)")
    bonus = validated(Cohort, json.loads(cohort_path.read_text(encoding="utf-8")), cohort_path)
    if not bonus.manifest:
        raise ConfigError(f"{cohort_path}: manifest: Field required")
    docs = [
        json.loads(f.read_text(encoding="utf-8"))
        for f in sorted(results.glob("*.json"))
        if not f.name.startswith("_")
    ]
    funded, cohort_sha256 = phoenix.read_cohort(cohort)
    m = bonus.manifest
    projects = leaderboard.entries(funded, docs, bonus, m.tip["time"])
    leaderboard.write(
        out,
        Leaderboard(
            schema=leaderboard.SCHEMA,
            data_as_of=m.tip["time"],
            tip=m.tip,
            provenance=m.model_copy(update={"cohort_sha256": cohort_sha256}),
            network_denominator=bonus.network_denominator,
            bonus=bonus,
            projects=projects,
        ),
    )
    print(f"leaderboard written to {out} ({len(projects)} project(s), data as of {m.tip['time']})")


@app.command("publish")
def cmd_publish(
    file: Annotated[
        Path, typer.Option(exists=True, dir_okay=False, help="the leaderboard file `export` wrote")
    ],
) -> None:
    """Send the leaderboard file to the platform (PHOENIX_URL, PHOENIX_CAMPAIGN_ID, PHOENIX_TOKEN)."""
    body = file.read_bytes()
    if len(body) > leaderboard.MAX_BYTES:
        raise ConfigError(f"{file}: over {leaderboard.MAX_BYTES} bytes, not sent")
    try:
        doc = json.loads(body)
    except ValueError as err:
        raise ConfigError(f"{file}: not JSON ({err}), not sent") from None
    sha = (doc.get("provenance") or {}).get("code_sha") if isinstance(doc, dict) else None
    if not isinstance(sha, str) or not SHA.fullmatch(sha):  # e.g. an image built without its stamp
        raise ConfigError(f"{file}: provenance.code_sha is {sha!r}, not the commit that counted it: not sent")
    answer = phoenix.publish(body)
    print(
        "leaderboard stored" if answer.get("created", True) else "leaderboard already stored: the same file"
    )


def main(argv: list[str] | None = None) -> int:
    """Runs one command; returns the exit code (1 with the message for a configuration or source error)."""
    try:
        app(argv, prog_name=SERVICE)
    except (ConfigError, SourceError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    except SystemExit as done:
        if done.code is None or isinstance(done.code, int):
            return done.code or 0
        raise  # a message, not a code: sys.exit prints it
    return 0


if __name__ == "__main__":
    sys.exit(main())
