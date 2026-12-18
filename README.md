# rokio-postgres

An experimental asynchronous PostgreSQL client for [Rattle](https://github.com/anthropics/rattle) on [Rokio](https://github.com/KiwiPopLLC/rokio). The API follows [tokio-postgres](https://docs.rs/tokio-postgres/latest/tokio_postgres/) where Rattle's bootstrap core permits it. Each client owns a loopback socket. Awaiting a request drives that connection directly.

```rust
use rokio_postgres::{Client, Error, Params};

async fn example(port: u16) -> Result<i32, Error> {
    let mut client = match Client::connect_loopback(port).await {
        Ok(c) => c,
        Err(e) => return Err(e),
    };
    let mut params = Params::new();
    if let Err(e) = params.int4(41) { return Err(e); }
    let row = match client.query_one(b"SELECT $1 + 1 AS answer", &params).await {
        Ok(row) => row,
        Err(e) => return Err(e),
    };
    row.try_get::<i32>(0)
}
```

Use a disposable local cluster with trusted local users. The client speaks protocol 3.0 over IPv4 loopback and requires immediate AuthenticationOk. Only use an isolated database configured for this test.

## Supported operations

- `Config::new()` defaults to port 5432, user `postgres` and database `postgres`. Set `port`, `user`, `dbname` and `application_name`, then await `config.connect()` or `connect(&config)`. Startup names accept 1 to 63 nonzero bytes.
- `Params` supports `push` via `types::ToSql`, plus `int2`, `int4`, `int8`, `boolean`, `text`, `bytea`, typed `null(oid)` and `raw(oid, bytes, len)`. SQL stays separate from parameter bytes. Native integer and bool values use network-order binary encodings.
- `query` returns owned `Rows`. Call `len` and `get(index)` to read each `Row`. Use `query_one` for exactly one result or `query_opt` for zero or one (`MaybeRow`). Cardinality mismatches return `Error::RowCount`.
- `prepare` asks PostgreSQL to infer types. `prepare_typed` accepts an array of parameter OIDs. Both return a named `Statement` with `param_count`, `params`, `columns`, `column_type` and `column_name`. Use the first `param_count()` entries of `params()`. Pass `&statement` to the usual query and execute methods. Bind checks parameter counts and exact OIDs before writing. Statements and portals carry their originating backend ID, private startup key and port, so reusing a process ID alone cannot transfer a handle to a new session. Keep statements with their originating client. Call `close_statement(statement)` to release the server resource, or close the connection.
- `query_typed`, `query_typed_one`, `query_typed_opt` and `execute_typed` accept SQL bytes and `Params`. All SQL-byte queries already send their parameter OIDs in Parse, so these methods share that single-round-trip implementation.
- `Row` supports `column_index` by exact name, `column_type`, `is_null`, `try_get` via `types::FromSql`, explicit signed integer and bool accessors, and `bytes` into a caller-owned buffer. Indices start at zero. Type mismatches, SQL NULL and missing columns are distinct errors.
- `execute` returns the affected row count from CommandComplete. `batch_execute` runs trusted SQL through the simple-query protocol, discarding results. Never interpolate untrusted values into a batch.
- `simple_query` retains ordered `RowDescription`, `Row` and `CommandComplete` messages across multiple trusted statements. Use `messages.get(index)`, then `SimpleQueryRow::try_get(column, &mut buffer)` for the exact text bytes.

### Transactions

- `transaction` returns a guard that exclusively borrows the client and offers the same query and execution methods. Await `commit` or `rollback` to release locks promptly. If a guard is dropped, the next request on the client rolls back first. An attempted commit after a server error rolls back and returns `TransactionAborted`. Avoid manual transaction control inside a guard.
- `build_transaction()` lets you set `isolation_level`, `read_only` and `deferrable` before awaiting `start()`. Use `transaction()` on a guard to open a nested transaction or `savepoint(b"name")` for an explicit name. Nested commit releases the savepoint. Nested rollback restores it and then releases it. A parent recovers dropped children before its next operation, even after an SQL error.

### Streaming and cancellation

- For larger result sets, use `tx.bind(&statement, &params)` and `tx.query_portal(&portal, max_rows)`. PostgreSQL retains the cursor between calls. Use page sizes from 1 to 64, with a smaller size for wide rows. Zero asks PostgreSQL for all remaining rows. Stop on a short page, then call `tx.close_portal(portal)` or end the transaction.
- `copy_in` and `copy_out` use one trusted COPY statement and stream raw payloads. For input, await `sink.send(&bytes, len)` for each chunk, then await `sink.finish()` for the row count. `sink.abort()` sends CopyFail and returns PostgreSQL's database error after synchronization. For output, await `stream.next(&mut buffer)` until `CopyChunk::Done(count)`. `CopyChunk::Data(len)` gives the number of bytes written. A short buffer returns `Capacity` and preserves the pending chunk for retry. Dropping either stream before synchronization prevents client reuse.
- Take a `cancel_token()` before borrowing a client or transaction for a long query. Its `cancel_query()` opens a separate loopback socket and requests cancellation. Check the original query result for SQLSTATE 57014. Cancellation can race completion. Dropping a query future does not send a cancellation request. `check_connection()` sends an empty simple query and waits for ReadyForQuery.

`query_int4` and `wire::encode` keep the original one-parameter API with a 448-byte SQL limit.

See the runnable examples in [mixed parameters](tests/advanced.rt), [prepared statements](tests/prepared.rt), [nested transactions](tests/nested.rt), [text messages](tests/text.rt), [server-side cursors and cancellation](tests/portal.rt), and [COPY](tests/copy.rt).

## Protocol and limits

The [encoder](src/packet.rt) sends Parse, Bind, Describe, Execute and Sync for an unnamed [extended query](https://www.postgresql.org/docs/current/protocol-flow.html#PROTOCOL-FLOW-EXT-QUERY). Named statements use Parse, Describe and Sync once. Repeated executions start with Bind. The [decoder](src/wire.rt) accepts fragmented frames. The client borrows the socket exclusively until ReadyForQuery. Server errors drain through synchronization before returning `Error::Database` with the five SQLSTATE bytes. `Error::code` exposes those bytes. I/O errors preserve the signed Linux error code.

| Resource | Limit |
| --- | --- |
| SQL | 1,536 bytes without embedded NULs |
| Parameters | 16 values sharing 2,048 bytes including four length bytes per value |
| Savepoints | 15 nested levels. Active names must be distinct and use 1 to 63 ASCII letters, digits or underscores |
| Simple query result | 64 messages sharing 4,096 bytes, including all frame headers |
| COPY | 4,091 payload bytes per frame. The stream can span any number of frames |
| Incoming frame | 4,096 bytes including header and tag |
| Extended query result | 16 columns, 64 rows, 4,096 bytes for names, field lengths and values |

These buffers also apply to `execute` when a statement returns rows. A row-count or result-byte overflow drains to ReadyForQuery and returns `Error::Capacity`. A frame or column overflow, cancellation during I/O, EOF, malformed reply or transport failure makes the client unavailable. Drop it and reconnect. Large chains of awaits can exhaust the Stage 0 stack. The tests drive separate operation groups on the same client with `block_on`.

Missing features include passwords and TLS, remote hosts, asynchronous notifications, pipelining, typed COPY conversion, a general-purpose row stream and a separate connection driver. No tracing or error-reporting library is required.

## Tests

After building `build/app`, run `python3 tests/run.py --wire-only` for packet separation, capacity and config limits, fragmented messages, invalid authentication and malformed frames.

For the full suite run `python3 tests/run.py` as a non-root user with `initdb` and `pg_ctl` on PATH. The runner starts its own trust-authenticated cluster on an ephemeral loopback port, tests it, then stops and removes it. The runner ignores PostgreSQL environment settings. On ARM Linux it uses x86-64 QEMU user mode.

The integration checks cover mixed binary values, integer boundaries, SQLSTATE 22012, NULL, cardinality, affected counts, recovery after overflow, transaction commit, explicit and deferred rollback, failed-child recovery, transaction isolation and access settings, parameter inference, prepared statement reuse and cleanup, text messages, cursor pagination, COPY in both directions, cancellation via PostgreSQL, progress of a separate Rokio timer during `pg_sleep`, and refusal to reuse a canceled stream.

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
