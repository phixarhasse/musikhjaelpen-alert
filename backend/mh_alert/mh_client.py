"""Client for the (undocumented) JSON API behind bossan.musikhjalpen.se.

Endpoints, as used by Musikhjälpen's own website:
  GET https://bossan.musikhjalpen.se/page-data/<slug>/page-data.json
      -> result.data.contentfulFundraiser.contentful_id
  GET https://bossan-api.musikhjalpen.se/server/entries/by-id/<id>
      -> {amount, donationCount, goal, title, modifiedUtc, ...}  (supports ETag / 304)
  GET https://bossan-api.musikhjalpen.se/server/entries/donations/<id>/<page>
      -> {donations: [{amount|null, name, paidUtc}], pageNumber, totalPageCount}  (newest first)
"""

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

SITE_URL = "https://bossan.musikhjalpen.se"
API_URL = "https://bossan-api.musikhjalpen.se/server/entries"
USER_AGENT = "mh-alert/2.0 (+https://github.com/phixarhasse/musikhjaelpen-alert)"

_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class MHError(Exception):
    pass


@dataclass(frozen=True)
class Fundraiser:
    id: str
    slug: str
    title: str


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    amount: int
    donation_count: int
    goal: int
    modified_utc: str | None


@dataclass(frozen=True)
class Donation:
    name: str | None
    amount: int | None  # None when the donor chose to hide the amount
    paid_utc: str
    seq: int = 0  # tells apart identical donations (same time, name and amount) on one page

    @property
    def key(self) -> str:
        raw = f"{self.paid_utc}|{self.name or ''}|{'' if self.amount is None else self.amount}"
        # seq 0 keeps the original key format so already stored donations still match.
        if self.seq:
            raw += f"|{self.seq}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DonationPage:
    donations: list[Donation]
    page: int
    total_pages: int


def parse_slug(value: str) -> str:
    """Accepts a full moneybox URL or a bare slug and returns the slug."""
    value = value.strip()
    if "://" in value or value.startswith("bossan."):
        parsed = urlparse(value if "://" in value else f"https://{value}")
        value = parsed.path
    slug = value.strip("/").split("/")[0] if value.strip("/") else ""
    if not slug or not _SLUG_RE.match(slug):
        raise MHError(f"Ogiltig bössa-adress: {value!r}")
    return slug


def _to_int(value) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return 0


class MHClient:
    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 10.0):
        self._client = client or httpx.AsyncClient(
            timeout=timeout, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get_json(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
        response = await self._client.get(url, headers=headers)
        if response.status_code == 304:
            return response
        if response.status_code == 404:
            raise MHError(f"Hittades inte (404): {url}")
        response.raise_for_status()
        return response

    async def resolve(self, moneybox: str) -> Fundraiser:
        slug = parse_slug(moneybox)
        response = await self._get_json(f"{SITE_URL}/page-data/{slug}/page-data.json")
        try:
            fundraiser = response.json()["result"]["data"]["contentfulFundraiser"]
            return Fundraiser(id=fundraiser["contentful_id"], slug=slug, title=fundraiser.get("title") or slug)
        except (ValueError, KeyError, TypeError) as exc:
            raise MHError(f"Kunde inte tolka bössan {slug!r} – är adressen rätt?") from exc

    async def get_entry(self, fundraiser_id: str, etag: str | None = None) -> tuple[Entry | None, str | None]:
        """Returns (entry, etag). entry is None when unchanged since `etag` (HTTP 304)."""
        headers = {"If-None-Match": etag} if etag else None
        response = await self._get_json(f"{API_URL}/by-id/{fundraiser_id}", headers=headers)
        if response.status_code == 304:
            return None, etag
        try:
            data = response.json()
            entry = Entry(
                id=data.get("id", fundraiser_id),
                title=data.get("title") or "",
                amount=_to_int(data.get("amount")),
                donation_count=_to_int(data.get("donationCount")),
                goal=_to_int(data.get("goal")),
                modified_utc=data.get("modifiedUtc"),
            )
        except (ValueError, AttributeError) as exc:
            raise MHError("Oväntat svar från bössa-API:t (by-id)") from exc
        return entry, response.headers.get("etag")

    async def get_donations(self, fundraiser_id: str, page: int = 0) -> DonationPage:
        response = await self._get_json(f"{API_URL}/donations/{fundraiser_id}/{page}")
        try:
            data = response.json()
            donations: list[Donation] = []
            occurrences: dict[tuple, int] = {}
            for d in data.get("donations") or []:
                name = (d.get("name") or "").strip() or None
                amount = None if d.get("amount") is None else _to_int(d.get("amount"))
                paid_utc = str(d.get("paidUtc") or "")
                seq = occurrences.get((name, amount, paid_utc), 0)
                occurrences[(name, amount, paid_utc)] = seq + 1
                donations.append(Donation(name=name, amount=amount, paid_utc=paid_utc, seq=seq))
            return DonationPage(
                donations=donations,
                page=_to_int(data.get("pageNumber", page)),
                total_pages=_to_int(data.get("totalPageCount", 1)),
            )
        except (ValueError, AttributeError) as exc:
            raise MHError("Oväntat svar från bössa-API:t (donations)") from exc
