import math
from datetime import datetime, timedelta, timezone

from mh_alert.mh_client import Donation, DonationPage, Entry, Fundraiser, MHError


def donation(index: int, amount: int | None = 50, name: str | None = None) -> Donation:
    paid = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(seconds=index)
    return Donation(name or f"Donor {index}", amount, paid.isoformat())


class FakeMH:
    def __init__(self, donations: list[Donation]):
        self.donations = list(donations)
        self.fail_donations = False

    def add(self, *donations: Donation) -> None:
        self.donations = sorted([*self.donations, *donations], key=lambda d: d.paid_utc, reverse=True)

    async def resolve(self, moneybox: str) -> Fundraiser:
        return Fundraiser(moneybox, moneybox, "Testbox")

    async def get_entry(self, fundraiser_id: str, etag: str | None = None):
        current = str([d.key for d in self.donations])
        if etag == current:
            return None, current
        return Entry(
            fundraiser_id, "Testbox", sum(d.amount or 0 for d in self.donations),
            len(self.donations), 10000, None,
        ), current

    async def get_donations(self, fundraiser_id: str, page: int = 0) -> DonationPage:
        if self.fail_donations:
            raise MHError("Donation list unavailable")
        return DonationPage(self.donations[page * 5:(page + 1) * 5], page, math.ceil(len(self.donations) / 5))

    async def aclose(self) -> None:
        pass
