# rokio-postgres

An experimental asynchronous PostgreSQL client for [Rattle](https://github.com/anthropics/rattle) on [Rokio](https://github.com/KiwiPopLLC/rokio). The first working version supports one binary `int4` parameter and one non-null binary `int4` result.

```rust
use rokio_postgres::{Client, Error};

async fn example(port: u16) -> Result<i32, Error> {
    let mut client = match Client::connect_loopback(port).await {
        Ok(client) => client,
        Err(error) => return Err(error),
    };
    client.query_int4(b"SELECT $1::int4", -42).await
}
```

Use a disposable local cluster only. The client connects to IPv4 loopback as user `postgres` in database `postgres` using PostgreSQL protocol 3.0. It requires an immediate AuthenticationOk and supports neither passwords nor TLS.

## Query lifecycle

The [wire codec](src/wire.rt) implements [extended query](https://www.postgresql.org/docs/current/protocol-flow.html#PROTOCOL-FLOW-EXT-QUERY) framing independently of sockets. Parse carries SQL and the parameter type. Bind carries the value. Describe, Execute and Sync follow. Supply a trusted SQL statement and pass the signed integer separately.

The [client](src/lib.rt) borrows the stream exclusively while a query is in flight. After a server error it drains the reply through an idle ReadyForQuery before returning `Error::Database` with the five SQLSTATE bytes. A later query may reuse the connection. Cancellation during I/O, EOF, invalid frames and transport failures leave the connection unavailable. Drop it and reconnect. Canceling a future does not send a PostgreSQL CancelRequest.

The SQL limit is 448 bytes without embedded NULs. The encoder writes into a caller-owned 512-byte buffer. The decoder accepts fragmented messages up to 4,096 bytes each including the tag and header. It rejects unsupported result shapes, pipelining and non-idle transaction status. Query and protocol errors use zero-based offsets within the SQL or current frame. I/O errors retain the signed Linux error code.

## Tests

After building `build/app`, run `python3 tests/run.py --wire-only` for packet separation, length boundaries, fragmented messages and malformed inputs. No database is needed for those checks.

For the full suite run `python3 tests/run.py` as a non-root user with `initdb` and `pg_ctl` on PATH. The runner starts its own trust-authenticated cluster on an ephemeral loopback port, tests it, then stops and removes it. Run this only on an isolated machine with trusted local users. The runner ignores PostgreSQL environment settings. On ARM Linux it uses x86-64 QEMU user mode.

The integration tests check signed integer boundaries, division by zero (SQLSTATE 22012), a successful query on the same connection after synchronization, progress of a separate Rokio timer during `pg_sleep`, and refusal to reuse a canceled stream. The Stage 0 executable is unproved. The tests exercise behavior and do not establish the source contracts.

## Reproduce the checks

Use Linux, Rustup, Git, Bash, GNU utilities, Python 3 and a C toolchain.
The integration build also needs a sibling [Rokio](https://github.com/KiwiPopLLC/rokio) checkout. On ARM Linux install x86-64 QEMU user mode.
Use paths without whitespace. From this checkout, set up the sibling
Rattle tree once, then run the checks.

```bash
git clone https://github.com/anthropics/rattle.git ../rattle
git -C ../rattle checkout --detach 3237c1496bb7566637d2bacf51c67d8c984d4e56
rustup toolchain install nightly-2026-08-15 --profile minimal
(cd ../rattle/antt && cargo +nightly-2026-08-15 build --locked --release -p antt \
  --config profile.release.lto=false --config profile.release.codegen-units=16)
python3 ../rokio/tools/build.py --rattle ../rattle --out build/app --crate rokio_postgres,rokio=src/lib.rt tests/main.rt
python3 tests/run.py
```

The tests execute x86-64 Linux programs produced by Rattle Stage 0 with a
minimal bootstrap core. Stage 0 uses `--unproved` and does not verify source
contracts or borrows. Restrict this experiment to trusted local inputs.
