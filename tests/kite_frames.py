"""Encode Kite WebSocket binary frames (the documented v3 layout) for tests and fixtures."""

from __future__ import annotations

import struct
from datetime import datetime
from decimal import Decimal


def full_packet(
    token: int,
    ltp: Decimal | str,
    volume: int,
    exchange_ts: datetime,
    *,
    last_trade_ts: datetime | None = None,
    bid: str = "0",
    ask: str = "0",
) -> bytes:
    paise = int(Decimal(ltp) * 100)
    head = struct.pack(
        ">IIIIIIIIIII",
        token,
        paise,
        1,  # last traded quantity
        paise,  # average price
        volume,
        0,
        0,
        paise,
        paise,
        paise,
        paise,
    )
    lt = int((last_trade_ts or exchange_ts).timestamp())
    tail = struct.pack(">IIIII", lt, 0, 0, 0, int(exchange_ts.timestamp()))
    bid_p, ask_p = int(Decimal(bid) * 100), int(Decimal(ask) * 100)
    depth = b""
    for i in range(10):
        price = bid_p if i < 5 else ask_p
        qty = 10 if price else 0
        depth += struct.pack(">IIHH", qty, price, 1 if qty else 0, 0)
    packet = head + tail + depth
    assert len(packet) == 184
    return packet


def frame(*packets: bytes) -> bytes:
    out = struct.pack(">H", len(packets))
    for p in packets:
        out += struct.pack(">H", len(p)) + p
    return out
