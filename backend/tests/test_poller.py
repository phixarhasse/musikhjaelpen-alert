import asyncio

import pytest

from mh_alert.db import Database
from mh_alert.mh_client import MHError
from mh_alert.models import Settings
from mh_alert.poller import Poller

from fakes import FakeMH, donation


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    yield database
    database.close()


def make_poller(db, mh):
    alerts: list[tuple] = []
    settings = Settings(moneybox="testbox")
    poller = Poller(db, mh, lambda: settings, lambda *args: alerts.append(args))
    return poller, alerts


async def test_first_run_baselines_without_alerting(db):
    mh = FakeMH([donation(i) for i in range(12, 0, -1)])
    poller, alerts = make_poller(db, mh)
    await poller.tick()
    assert alerts == []
    assert poller.status.amount == 600

    await poller.tick()  # unchanged -> 304 path
    assert alerts == []


async def test_burst_between_polls_alerts_each_donation_oldest_first(db):
    mh = FakeMH([donation(i) for i in range(3, 0, -1)])
    poller, alerts = make_poller(db, mh)
    await poller.tick()

    mh.add(*[donation(i, amount=i * 10) for i in range(4, 12)])  # 8 new, spans 2 pages
    await poller.tick()

    assert [a[0] for a in alerts] == [f"Donor {i}" for i in range(4, 12)]
    assert [a[1] for a in alerts] == [i * 10 for i in range(4, 12)]


async def test_reset_forgets_stored_data_and_rebaselines_without_alerting(db):
    mh = FakeMH([donation(1)])
    poller, alerts = make_poller(db, mh)
    await poller.tick()
    mh.add(donation(2))
    await poller.tick()
    assert len(alerts) == 1

    _, deleted = await poller.reset()
    assert deleted == 2
    assert poller.status.detected_total == 0

    mh.add(donation(3))
    await poller.tick()  # new baseline, including donation 3
    assert len(alerts) == 1
    mh.add(donation(4))
    await poller.tick()
    assert [a[0] for a in alerts[1:]] == ["Donor 4"]


async def test_restart_does_not_realert(db):
    mh = FakeMH([donation(1)])
    poller, alerts = make_poller(db, mh)
    await poller.tick()
    mh.add(donation(2))
    await poller.tick()
    assert len(alerts) == 1

    restarted, alerts_after = make_poller(db, mh)
    await restarted.tick()
    assert alerts_after == []
    mh.add(donation(3))
    await restarted.tick()
    assert [a[0] for a in alerts_after] == ["Donor 3"]


async def test_hidden_amount_and_late_inserted_donation(db):
    mh = FakeMH([donation(i) for i in range(5, 0, -1)])
    poller, alerts = make_poller(db, mh)
    await poller.tick()

    late = donation(0, amount=None, name="Sen Swish")  # older timestamp, shows up below known ones
    mh.donations.insert(2, late)
    await poller.tick()
    assert alerts == [("Sen Swish", None, 250, late.key)]


async def test_donation_list_failure_retries_then_falls_back_without_double_alert(db):
    mh = FakeMH([donation(1)])
    poller, alerts = make_poller(db, mh)
    await poller.tick()

    mh.add(donation(2, amount=100))
    mh.fail_donations = True
    for _ in range(2):
        with pytest.raises(MHError):
            await poller.tick()
    assert alerts == []

    await poller.tick()  # third failure -> fallback alert for the total increase
    assert alerts == [(None, 100, 150, None)]

    mh.fail_donations = False
    mh.add(donation(3, amount=20))
    await poller.tick()  # list works again: re-baseline, so donation 2/3 are not alerted twice
    assert len(alerts) == 1

    mh.add(donation(4, amount=30))
    await poller.tick()
    assert [a[0] for a in alerts[1:]] == ["Donor 4"]


async def test_changing_moneybox_resolves_again(db):
    mh = FakeMH([donation(1)])
    settings = Settings(moneybox="first")
    poller = Poller(db, mh, lambda: settings, lambda *a: None)
    await poller.tick()
    settings.moneybox = "second"
    await poller.tick()
    assert poller.status.moneybox == "second"
    assert poller.status.state == "ok"


async def test_run_loop_survives_errors(db):
    class Broken(FakeMH):
        async def resolve(self, moneybox):
            raise RuntimeError("network down")

    poller, _ = make_poller(db, Broken([]))
    task = asyncio.create_task(poller.run())
    await asyncio.sleep(0.05)
    assert not task.done()
    assert poller.status.state == "error"
    assert poller.status.consecutive_errors >= 1
    task.cancel()
