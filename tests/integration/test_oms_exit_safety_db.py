"""Exit safety (D9) against PostgreSQL: modify rejected, dual exits, incidents."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import Engine

from tests.integration.test_oms_db import Harness, db  # noqa: F401 - db is a fixture

pytestmark = pytest.mark.db


@pytest.mark.req("A-EXIT-PRICING")
async def test_rejected_modify_is_replaced_by_a_fresh_exit_order(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "PROTECTED"

    h.broker.fail_modify = "reject"
    await h.oms.exit_position(pid, Decimal("99"), "flatten")
    live = [o for o in h.orders(pid) if o.leg in ("STOP", "FLATTEN") and o.state.live]
    assert len(live) == 1  # still one exit-side order
    assert live[0].leg == "FLATTEN"
    assert live[0].limit_price == Decimal("99")
    stop = next(o for o in h.orders(pid) if o.leg == "STOP")
    assert stop.state.terminal

    h.tick("99.5", 1000)
    await h.oms.sync()
    pos = h.position(pid)
    assert (pos.state, pos.net_qty) == ("CLOSED", 0)
