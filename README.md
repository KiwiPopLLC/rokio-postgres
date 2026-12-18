# rokio-postgres

An experimental asynchronous PostgreSQL client for [Rattle](https://github.com/anthropics/rattle), designed to run on [Rokio](https://github.com/KiwiPopLLC/rokio).

**Status** — Design stage. There is no runnable release yet.

## First milestone

Connect to a local PostgreSQL instance, execute `SELECT $1::int4` with a bound parameter, and read the result without blocking other tasks.

- Decode PostgreSQL messages even when a single message spans multiple reads.
- Send parameter values separately from SQL text using the [extended query protocol](https://www.postgresql.org/docs/current/protocol-flow.html#PROTOCOL-FLOW-EXT-QUERY).
- Check that a failed query followed by synchronization leaves the connection ready for another query.

Rokio will handle task scheduling and socket readiness. This library will handle PostgreSQL messages, query parameters, and result rows.
