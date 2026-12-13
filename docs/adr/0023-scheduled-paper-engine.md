# ADR-023: Scheduled paper engine, operator commands, breakers, reconciliation and restart

- Status: Accepted for review (13 Dec 2026, M4c)
- Source: M4 plan approved by Raj on 12 Dec 2026 (M4c scope); architecture v2.1 sections 3
  and 7; ADR-0005 (queue and outbox), ADR-0006 (UNKNOWN is live), ADR-0015 (single engine),
  ADR-0021 (paper broker)

## Context

M4a and M4b built the OMS, the paper broker and a trading session driven by replayed
prices. M4c makes `algot engine --env paper` trade every day on the live Kite feed, under
operator control, and survive restarts, still with no possibility of a real order.

## Decision

1. **One session a day, inside the engine process.** The engine (already holding the
   single-engine lock) runs a scheduler (`engine/daily.py`): from `session.universe_build`
   on each trading day of the NSE calendar it plans the day from the F&O close (refusing a
   day that does not fit the frozen times), reads the day's Kite token from the file
   `algot kite login --token-file` writes (or `ALGOT_KITE_ACCESS_TOKEN`), builds the
   universe from the database (fail closed), and runs until the close plus the bar delay.
   A day's paper run is identified by `runs.notes = 'paper session YYYY-MM-DD'`.
2. **Bounded queue, single consumer.** Feed events go through an `asyncio.Queue` of
   `engine.event_queue_max`; one loop handles feed events, the 1-second clock, commands and
   reconciliation in turn, so session state is never touched concurrently. A full queue
   drops the event and trips the latching `queue_overflow` breaker.
3. **Operator commands through the `commands` table.** The CLI (`algot ops`) inserts rows;
   the engine polls every second (idle or in a session), claims rows with
   `FOR UPDATE SKIP LOCKED`, applies them and records `COMMAND_DONE`, `COMMAND_REJECTED` or
   `COMMAND_FAILED`. Commands: `kill` (exit everything, no entries for the rest of the day,
   block the next session), `flatten` (exit everything, pause), `pause`, `resume` (not after
   a kill), `unblock` (writes `NEXT_SESSION_UNBLOCKED`). Kill, pause and latching breakers
   are events, so they survive a restart of the same day. Telegram and the API write the
   same rows in M5.
4. **Breakers** (`risk/breakers.py`, pure): daily loss, consecutive losses and orders per
   day latch for the session; stale data and UNKNOWN orders follow their input; a
   reconciliation mismatch stays until the operator resumes after a clean reconciliation;
   foreign positions clear on a clean reconciliation. Every trip and clear is an event; a
   trip also queues an alert. Any active breaker refuses entries (`risk:breaker`); open
   positions keep their stops and exits (spec section 7).
5. **Reconciliation** (`oms/reconcile.py`) at start-up (before any entry: entries are
   refused as `unreconciled` until it has run), every `engine.reconcile_interval_seconds`
   (60) and at the end of the day. It syncs first, then compares broker net positions,
   orders and fills with the database and checks each position against its executions.
   Outcomes CLEAN, RESOLVED (the sync recorded something missed, then the books agree) and
   MISMATCH (a `RECONCILIATION_MISMATCH` event with a CRITICAL alert, and the `mismatch`
   breaker). A broker position or order on an instrument AlgoT did not trade today is a
   foreign position (A-ACCOUNT).
6. **Restart resumes the day.** The paper exchange lives in the engine process, so a
   restart rebuilds it from the run's acknowledged orders and executions
   (`store.broker_view`, `PaperBroker.restore`). Open positions, the one-try-a-day keys and
   kill/pause state are restored from the database, and the strategies are warmed up from
   today's stored live bars (their proposals for past bars are discarded). An intent still
   PENDING_SUBMIT that the broker does not know becomes UNKNOWN (`RESTART_UNRESOLVED`): it
   stays live and blocks entries; the entry is never placed again (ADR-0006).
7. **Alerts** are written with their cause in one transaction (`alerts/outbox.py`) and sent
   by a separate task (`alerts/sender.py`): Telegram when `ALGOT_TELEGRAM_BOT_TOKEN` and
   `alerts.telegram_chat_id` are set, otherwise the engine log. Failures back off
   exponentially and end as FAILED after `alerts.max_attempts`; the engine trades either
   way (NFR-05).
8. **Rate limiting** (`broker/ratelimit.py`): every broker call goes through sliding-window
   limiters, 8 order calls a second (hard ceiling 9, NFR-11) and 180 a minute (Kite allows
   10 and 200), and 8 reads a second. A call waits for a slot; nothing is dropped.
9. **No real orders.** The only `OrderBroker` implementations are `PaperBroker` and the
   rate-limiting wrapper; `tests/unit/test_no_real_orders.py` fails CI if any Kite order
   endpoint, the `kiteconnect` SDK, or network code in the order path appears. Live mode
   runs no trading service before M6.

## Alternatives rejected

- A separate process per day started by a systemd timer: two processes would contend for
  the single-engine lock around the session boundaries, and the commands poller would be
  down between sessions.
- Persisting the paper exchange in its own tables: the orders and executions tables already
  hold everything needed to rebuild it, and a second copy could disagree.
- Token buckets for the rate limit: banked tokens plus refill can exceed the limit inside
  one window; sliding windows cannot.

## Consequences

Paper trading now exercises kill, breakers, reconciliation and restart paths that M6
acceptance requires ("one mid-session restart recovered; every breaker exercised"). Engine
exit code 7 (`SESSION_ERROR`) means the trading service failed; systemd restarts the engine
and the day's run resumes. Raw ticks stay unrecorded in paper (ADR-0021); live 1-minute bars
are stored as `source = 'live'`, which also feeds the strategy warm-up after a restart.
