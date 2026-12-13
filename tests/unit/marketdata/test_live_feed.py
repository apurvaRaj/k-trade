"""WebSocket feed (against a local server), tick recorder and replay, live bar service."""

from __future__ import annotations

import asyncio
import http
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import websockets

from algot.broker.fixtures import RecordedTickFeed
from algot.broker.kite import KiteTickFeed
from algot.broker.marketdata import (
    AuthError,
    FeedConnected,
    FeedDisconnected,
    FeedEvent,
    FeedTicks,
)
from algot.marketdata.bars import BarBuilder, BarFlag
from algot.marketdata.live import LiveBarService, TickRecorder, session_until
from tests.kite_frames import frame, full_packet

pytestmark = pytest.mark.req("FR-03")

OPEN = datetime(2026, 12, 7, 3, 45, tzinfo=UTC)
CLOSE = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def at(minute: int, second: int = 0) -> datetime:
    return OPEN + timedelta(minutes=minute, seconds=second)


async def test_feed_subscribes_in_full_mode_and_reconnects() -> None:
    received: list[object] = []
    connections = 0

    async def server(ws: websockets.ServerConnection) -> None:
        nonlocal connections
        connections += 1
        received.append(json.loads(await ws.recv()))
        received.append(json.loads(await ws.recv()))
        await ws.send(b"\x00")  # heartbeat
        await ws.send(frame(full_packet(738561, "100", 10, at(0, 1))))
        await ws.close()

    async with websockets.serve(server, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        feed = KiteTickFeed("k", "t", now=lambda: at(0, 2), url=f"ws://127.0.0.1:{port}")
        events: list[FeedEvent] = []
        async for ev in feed.events([738561]):
            events.append(ev)
            if sum(isinstance(e, FeedConnected) for e in events) == 2:
                break
    assert received[0] == {"a": "subscribe", "v": [738561]}
    assert received[1] == {"a": "mode", "v": ["full", [738561]]}
    kinds = [type(e).__name__ for e in events]
    assert kinds == ["FeedConnected", "FeedTicks", "FeedDisconnected", "FeedConnected"]
    ticks = events[1]
    assert isinstance(ticks, FeedTicks)
    assert ticks.ticks[0].cumulative_volume == 10
    assert connections == 2


async def test_feed_error_message_disconnects() -> None:
    async def server(ws: websockets.ServerConnection) -> None:
        await ws.recv()
        await ws.recv()
        await ws.send(json.dumps({"type": "error", "data": "bad token"}))
        await asyncio.sleep(1)

    async with websockets.serve(server, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        feed = KiteTickFeed("k", "t", now=lambda: OPEN, url=f"ws://127.0.0.1:{port}")
        events: list[FeedEvent] = []
        async for ev in feed.events([1]):
            events.append(ev)
            if isinstance(ev, FeedDisconnected):
                break
    assert isinstance(events[-1], FeedDisconnected)
    assert events[-1].reason == "MarketDataError"


@pytest.mark.parametrize(("status", "fatal"), [(403, True), (503, False)])
async def test_feed_stops_only_when_the_login_is_rejected(status: int, fatal: bool) -> None:
    async def server(ws: websockets.ServerConnection) -> None: ...

    def refuse(ws: websockets.ServerConnection, request: object) -> object:
        return ws.respond(http.HTTPStatus(status), "no")

    events: list[FeedEvent] = []
    async with websockets.serve(server, "127.0.0.1", 0, process_request=refuse) as srv:  # type: ignore[arg-type]
        port = srv.sockets[0].getsockname()[1]
        feed = KiteTickFeed(
            "k", "t", now=lambda: OPEN, url=f"ws://127.0.0.1:{port}", max_backoff_s=0.01
        )

        async def consume() -> None:
            async for ev in feed.events([1]):
                events.append(ev)
                if len(events) == 2:
                    break

        if fatal:
            with pytest.raises(AuthError, match="log in again"):
                await consume()
        else:
            await consume()
    assert [type(e) for e in events] == [FeedDisconnected] * (1 if fatal else 2)


def _session_events() -> list[FeedEvent]:
    t = 738561
    return [
        FeedConnected(at(-10)),
        FeedTicks(at(-1), [], frame(full_packet(t, "100", 1_000, at(-1)))),
        FeedTicks(at(0, 1), [], frame(full_packet(t, "101", 1_100, at(0, 1)))),
        FeedTicks(at(0, 50), [], frame(full_packet(t, "102", 1_300, at(0, 50)))),
        FeedDisconnected(at(1, 10), "OSError"),
        FeedConnected(at(2, 30)),
        FeedTicks(at(2, 40), [], frame(full_packet(t, "103", 1_600, at(2, 40)))),
        FeedTicks(at(3, 5), [], frame(full_packet(t, "104", 1_650, at(3, 5)))),
    ]


def _write_recording(path: Path) -> None:
    rec = TickRecorder(path)
    for ev in _session_events():
        rec.write(ev)
    rec.close()


async def test_recording_replays_into_the_same_bars(tmp_path: Path) -> None:
    path = tmp_path / "ticks" / "20261207.ndjson"
    _write_recording(path)
    events = [ev async for ev in RecordedTickFeed(path).events([738561])]
    assert [type(e).__name__ for e in events] == [
        "FeedConnected",
        "FeedTicks",
        "FeedTicks",
        "FeedTicks",
        "FeedDisconnected",
        "FeedConnected",
        "FeedTicks",
        "FeedTicks",
    ]
    clock = {"now": OPEN}
    svc = LiveBarService(BarBuilder(OPEN, CLOSE), None, lambda: clock["now"])
    for ev in events:
        clock["now"] = ev.at if isinstance(ev, FeedConnected | FeedDisconnected) else ev.received_at
        svc.handle(ev)
    clock["now"] = CLOSE + timedelta(seconds=5)
    summary = svc.finish()
    bars = {b.ts: b for b in svc.bars}
    assert bars[at(0)].volume == 300
    assert not bars[at(0)].flags & BarFlag.INCOMPLETE  # the disconnect came after 09:16
    assert at(1) not in bars  # no ticks before the disconnect: unresolved, no bar invented
    assert bars[at(2)].unattributed_volume == 300
    assert bars[at(2)].flags & BarFlag.INCOMPLETE
    assert bars[at(3)].volume == 50
    assert summary["tokens"]["738561"]["preopen_volume"] == 1_000
    assert len(summary["gaps"]) == 1


async def test_service_run_consumes_the_feed_and_stops_at_the_deadline(tmp_path: Path) -> None:
    path = tmp_path / "rec.ndjson"
    _write_recording(path)
    before = LiveBarService(BarBuilder(OPEN, CLOSE), None, lambda: at(-20))
    await before.run(RecordedTickFeed(path), [738561], until=CLOSE)
    assert before.builder.stats(738561).preopen_volume == 1_000  # every event consumed

    after = LiveBarService(BarBuilder(OPEN, CLOSE), None, lambda: CLOSE)
    await after.run(RecordedTickFeed(path), [738561], until=session_until(at(3), timedelta(0)))
    assert after.builder.stats(738561).preopen_volume is None  # stopped after the first event


def test_events_without_exchange_time_are_skipped() -> None:
    svc = LiveBarService(BarBuilder(OPEN, CLOSE), None, lambda: at(0, 5))
    quote_only = frame(full_packet(5, "1", 1, at(0, 1))[:44])
    from algot.broker.kite import parse_tick_frame

    assert svc.handle(FeedTicks(at(0, 5), parse_tick_frame(quote_only), quote_only)) == []


def test_recorder_compresses_on_close_and_replays_gz(tmp_path: Path) -> None:
    path = tmp_path / "ticks" / "20261214-paper.ndjson"
    rec = TickRecorder(path)
    for ev in _session_events():
        rec.write(ev)
    rec.close()
    assert path.exists()  # close never compresses: it runs in the trading loop
    from algot.marketdata.live import compress_recording

    assert compress_recording(path) is not None
    assert not path.exists()
    gz = path.with_name(path.name + ".gz")
    assert gz.exists()

    async def count() -> int:
        return len([e async for e in RecordedTickFeed(gz).events([738561])])

    assert asyncio.run(count()) == len(_session_events())


def test_recorder_stops_when_disk_is_low_and_reports_once(tmp_path: Path) -> None:
    stops: list[str] = []
    path = tmp_path / "ticks" / "x.ndjson"
    rec = TickRecorder(path, min_free_bytes=2**62, check_every=1, on_stop=stops.append)
    for ev in _session_events():
        rec.write(ev)  # must not raise
    assert len(stops) == 1
    assert rec.stopped_reason is not None
    assert path.read_text() == ""


def test_compress_finished_recordings_skips_today(tmp_path: Path) -> None:
    from algot.marketdata.live import compress_finished_recordings

    old, today = tmp_path / "20261211-paper.ndjson", tmp_path / "20261214-paper.ndjson"
    old.write_text('{"k":"connected"}\n')
    today.write_text("x\n")
    done = compress_finished_recordings(tmp_path, keep=today)
    assert done == [tmp_path / "20261211-paper.ndjson.gz"]
    assert today.exists()
    assert not old.exists()


def test_restart_never_overwrites_an_earlier_recording(tmp_path: Path) -> None:
    from datetime import date

    from algot.marketdata.live import compress_finished_recordings, next_part_path

    day = date(2026, 12, 14)
    first = next_part_path(tmp_path, day, "paper")
    first.write_text('{"k":"connected","t":"2026-12-14T09:15:00+05:30"}\n')
    compress_finished_recordings(tmp_path)
    second = next_part_path(tmp_path, day, "paper")
    assert second != first
    second.write_text("again\n")
    compress_finished_recordings(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "20261214-paper.part1.ndjson.gz",
        "20261214-paper.part2.ndjson.gz",
    ]


def test_compress_never_replaces_an_existing_gz(tmp_path: Path) -> None:
    from algot.marketdata.live import compress_recording

    plain = tmp_path / "a.ndjson"
    (tmp_path / "a.ndjson.gz").write_bytes(b"earlier")
    plain.write_text("x\n")
    assert compress_recording(plain) == tmp_path / "a.ndjson.1.gz"
    assert (tmp_path / "a.ndjson.gz").read_bytes() == b"earlier"


async def test_replay_tolerates_a_truncated_last_line(tmp_path: Path) -> None:
    path = tmp_path / "ticks" / "t.ndjson"
    _write_recording(path)
    full = len([e async for e in RecordedTickFeed(path).events([738561])])
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"t": "2026-12-07T09:2')  # killed mid-write
    assert len([e async for e in RecordedTickFeed(path).events([738561])]) == full


def test_recorder_write_errors_and_callback_errors_never_escape(tmp_path: Path) -> None:
    def boom(reason: str) -> None:
        raise RuntimeError("alert failed")

    rec = TickRecorder(tmp_path / "x.ndjson", on_stop=boom)
    assert rec._fh is not None
    rec._fh.close()  # the next write raises ValueError, not OSError
    for ev in _session_events():
        rec.write(ev)
    assert rec.stopped_reason is not None
