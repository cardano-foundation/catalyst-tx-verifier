"""Phoenix, the Catalyst platform: it names the funded cohort and takes the leaderboard file.

Only the `cohort` and `publish` commands reach it. `export` reads the cohort file `cohort` saved,
so a leaderboard can be rebuilt from saved inputs."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Literal

from pydantic import Field

from .models.base import ConfigError, Frozen, validated
from .settings import PhoenixSettings
from .sources.base import SourceError

log = logging.getLogger(__name__)

FINAL = {
    401: "missing or wrong token",
    404: "unknown campaign",
    409: "data_as_of is older than the stored file, or the campaign is not certified",
    413: "file too large",
    422: "unsupported schema, invalid file or unknown proposal_id",
}


class Funded(Frozen):
    """One project of the campaign's funded list, as far as the leaderboard needs it."""

    proposal_id: str = Field(alias="proposalId")
    title: str
    award_ada: int = Field(alias="awardAmount")  # whole ADA
    funding_status: Literal["onboarded", "offboarded"] = Field(alias="fundingStatus")

    @property
    def onboarded(self) -> bool:
        return self.funding_status == "onboarded"


def read_cohort(path: Path) -> tuple[list[Funded], str]:
    """-> (the funded projects, sha256 of the file)"""
    blob = Path(path).read_bytes()
    return parse_cohort(blob, path), hashlib.sha256(blob).hexdigest()


def parse_cohort(blob: bytes, where) -> list[Funded]:
    try:
        doc = json.loads(blob)
    except ValueError as e:
        raise ConfigError(f"{where}: not JSON: {e}") from e
    # a bare list or {"items": [...]}; any other envelope is refused
    items = doc.get("items") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        raise ConfigError(f"{where}: no list of funded projects")
    cohort = [validated(Funded, item, f"{where} [{n}]") for n, item in enumerate(items)]
    if len({i.proposal_id for i in cohort}) < len(cohort):
        raise ConfigError(f"{where}: a proposal is listed twice")
    return cohort


def _base() -> tuple[PhoenixSettings, str, str]:
    """-> (the settings, the API root, the campaign id as a path segment). https only, so the token
    never travels in the clear outside: plain http is for a server on this machine, or a Kubernetes
    service in the same cluster."""
    s = PhoenixSettings()
    url = urllib.parse.urlsplit(s.url)
    host = url.hostname or ""
    inside = host in ("localhost", "127.0.0.1") or host.endswith(".svc.cluster.local")
    if not (url.scheme == "https" or (url.scheme == "http" and inside)):
        raise ConfigError("set PHOENIX_URL to an https address (http only for a *.svc.cluster.local service)")
    if not s.campaign_id:
        raise ConfigError("set PHOENIX_CAMPAIGN_ID")
    return s, s.url.rstrip("/") + "/v1", urllib.parse.quote(s.campaign_id, safe="")


def _send(
    request: urllib.request.Request, what: str, pause_s: float = 2.0, attempts: int = 5, secret: str = ""
) -> bytes:
    """The response body. A 5xx or a network error is temporary: tried again, waiting twice as long
    each time (the same request is safe to repeat). Any other failure is final. `secret` is never
    shown, even if the server echoes it."""
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=60) as r:  # http(s) only: _base
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500:
                body = e.read(2000).decode("utf-8", "replace").strip()
                body = body.replace(secret, "***") if secret else body
                raise SourceError(
                    f"{what}: HTTP {e.code}{': ' + FINAL[e.code] if e.code in FINAL else ''}"
                    f"{' (' + body + ')' if body else ''}"
                ) from e
            problem = f"HTTP {e.code}"
        except (OSError, http.client.HTTPException) as e:  # refused, timed out, dropped half-way
            problem = str(e) or type(e).__name__
        if attempt < attempts - 1:
            log.warning(f"{what}: {problem}; trying again")
            time.sleep(pause_s * 2**attempt)
    raise SourceError(f"{what}: {problem} after {attempts} attempts")


def fetch_cohort(**retry) -> bytes:
    """The campaign's funded list, as served (public, no token)."""
    _, root, campaign = _base()
    url = f"{root}/campaigns/{campaign}/funded"
    return _send(urllib.request.Request(url, headers={"Accept": "application/json"}), "cohort", **retry)


def publish(body: bytes, **retry) -> dict:
    """Sends the leaderboard file as it is. -> the platform's answer."""
    s, root, campaign = _base()
    token = s.token.get_secret_value()
    if not token:
        raise ConfigError("set PHOENIX_TOKEN")
    url = f"{root}/integrations/campaigns/{campaign}/leaderboard"
    request = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        answer = json.loads(_send(request, "publish", secret=token, **retry))
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        answer = {}  # stored all the same: the status said so
    for warning in answer.get("warnings") or []:
        log.warning(f"publish: {warning}")
    return answer
