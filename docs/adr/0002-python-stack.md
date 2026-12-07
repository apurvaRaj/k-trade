# ADR-002: Python 3.12, asyncio, FastAPI, Pydantic v2, SQLAlchemy 2

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Research, the Kite SDK and the engine should share one language. One-minute bars need no low-latency language.

## Decision

Python 3.12 managed with uv (locked dependencies with hashes). asyncio in the engine; Pydantic v2 for config, events and API models; SQLAlchemy 2 with psycopg 3; FastAPI for the operator API (added in M4).

## Alternatives rejected

Go, Rust, Java.

## Consequences

Best research ecosystem and Kite's official SDK. Type safety comes from mypy --strict and Pydantic validation rather than the compiler.
