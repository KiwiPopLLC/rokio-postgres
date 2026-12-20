# rokio-postgres

> **Developer preview · v0.1.0-preview.1** · [Install the libraries](https://github.com/KiwiPopLLC/raxum/tree/main/docs) · [Verification](CHANGELOG.md) · [Contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [Apache-2.0](LICENSE)

An experimental asynchronous PostgreSQL client for [Rattle](https://github.com/anthropics/rattle) on [Rokio](https://github.com/KiwiPopLLC/rokio). The API follows [tokio-postgres](https://docs.rs/tokio-postgres/latest/tokio_postgres/) where Rattle's bootstrap core permits it. A client drives an IP socket directly or transfers it to a connection task. Use [Rokio PR 19](https://github.com/KiwiPopLLC/rokio/pull/19) or its merged revision for owned request channels.

```rattle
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

## Standard core on main

For applications combining these libraries, use [crates-standard](crates-standard)
with the pinned Rattle checkout at `../rattle` and the build command below.
Use Rokio at `d49c2c64` or later beside this checkout. For the optional
OpenSSL adapter, substitute `crates-native-standard` for `crates-native`
in the native build. TLS configuration and server checks are unchanged.

## Bound queries

```rattle
use rokio_postgres::{Client, Error, query};

async fn answer(client: &mut Client) -> Result<i32, Error> {
    let q = query(b"SELECT $1::int4 + $2::int4 AS answer").bind(&40i32).bind(&2i32);
    q.fetch_scalar::<i32, Client>(client).await
}
```

A query borrows SQL bytes or a prepared statement and owns the binary
parameters. Pass `&mut client` or `&mut transaction` to the same methods.
Each `bind` encodes a borrowed `ToSql` value immediately. The first error
stops later encoding and is reported by `arguments()` or execution before
any network traffic. The usual 16-parameter and 2,048-byte limits apply.

- `fetch_one` returns the first row, with `RowCount(0)` for empty output.
  `fetch_optional` returns `MaybeRow`. Both drain extra rows and report late
  errors. Use `Client::query_one` when exactly one row is required.
- `fetch_scalar` decodes column zero of the first row. `fetch_all` returns
  bounded `Rows`. For large results, use `fetch` and drain the `RowStream`
  with `next` or `finish` before reuse. `execute` returns the affected count.
- The [tests](tests/query.rt) exercise parameter errors, result draining
  and nested rollback. Focused AnTT verification of `query-appended`
  covers the single-parameter count check. Execution still depends on
  the client, stream and server.

## Typed JSON columns

Use [crates-json](crates-json) with sibling Ravel and Ravel JSON checkouts
for the optional `rokio_postgres_json` adapter. The core client has no
codec dependency. Both wrappers support `ToSql`, `FromSql` and `SqlType`.

```rattle
use ravel::{Serialize, Deserialize};
use rokio_postgres::{Client, Error, query};
use rokio_postgres_json::Json;

#[derive(Serialize, Deserialize, Drop)]
struct Item { id: u32, active: bool }

async fn round_trip(client: &mut Client) -> Result<Json<Item>, Error> {
    let q = query(b"SELECT $1::jsonb").bind(&Json(Item { id: 7, active: true }));
    q.fetch_scalar(client).await
}
```

`Json<T>` writes JSONB version 1 and reads JSONB or JSON. `JsonText<T>`
writes and reads JSON. Use `Option<Json<T>>` for SQL NULL and
`Json<Option<T>>` for a JSON null. A single parameter can carry up to
2,043 serialized bytes for JSONB or 2,044 for JSON. Parameters share
the existing 2,048-byte packet budget. Decoding uses dynamic storage
within the client's row size limit. Serialization occurs before binding
so a failure leaves other parameters intact.

A schema mismatch returns `JsonData(offset)`, syntax errors return
`JsonSyntax(offset)` and unknown binary versions return `JsonVersion(byte)`.
Offsets refer to the JSON payload. PostgreSQL can normalize JSONB text.
The [adapter tests](tests/json.rt) check exact capacity boundaries offline.
Pass an absolute Unix socket path on stdin to also run live round trips,
null handling and rejection tests. The focused `room` theorem covers
space for the binary version prefix. It does not establish codec or
database correctness.

## Bounded connection pools

Share one `PgPool<N>` by reference among tasks on one Rokio driver.
The pool owns its configuration and opens sockets on demand. Choose
a small positive capacity. Each slot reserves inline storage for a full
client, including its protocol buffers. Check the stack budget of the
calling task. Up to 32 pending acquisitions can wait in FIFO order.

```rattle
use rokio_postgres::{Config, Error, PgPool, query};

async fn read(pool: &PgPool<2>, id: i32) -> Result<i32, Error> {
    let q = query(b"SELECT $1::int4").bind(&id);
    pool.fetch_scalar(&q).await
}
```

Use `PgPool::<2>::connect_lazy(config)` for local connections. This uses
`Config::connect` and rejects required TLS or channel binding. For verified
TLS, link the optional native adapter and use
`Pool::<_, 2>::with_connector(TlsConnector { config, hostname, ca_file, password })`.
The connector borrows the three byte arrays for the pool lifetime. Set
`config.channel_binding(ChannelBinding::Require)` to require SCRAM-PLUS.
See the [native pool test](tests/native.rt). A custom `Connector` must
open fresh sessions with one consistent identity and security policy.

- `fetch_one`, `fetch_optional`, `fetch_all`, `fetch_scalar` and `execute`
  borrow a query and return the session after use. A failed reset closes
  the session and preserves the original query result. An idle health
  check may cause a reconnect before sending SQL. Queries are never replayed.
- For streaming or transactions, await `pool.acquire()`. The lease implements
  `Executor` and has a `transaction()` method. Finish the stream or transaction,
  then await `lease.release()` to return the connection. Release checks for
  an idle session and runs `DISCARD ALL`. Prepared statements, temporary
  tables, settings and LISTEN registrations do not survive checkout.
- Dropping a lease or cancelling an in-flight operation closes its socket
  and returns the permit. Use `rokio::time::timeout` to bound waits.
  Closing a socket cannot undo an already committed statement.
- `available()` counts free permits. `close()` closes idle sockets and wakes
  waiters with `Error::PoolClosed`. Existing borrowers can finish.

[Pool tests](tests/pool.rt) exercise reuse, session isolation, cancellation,
parallel acquisition and shutdown. The focused AnTT check `pool-reusable`
covers the ready flag, idle status and transaction depth decision. It
does not prove scheduling, cleanup, transport or server behavior.

## Endpoints and authentication

`Config::hostaddr([127, 0, 0, 1])` selects the default address explicitly.
For IPv6, call `hostaddr_v6(bytes, scope_id)`. Set `port` independently.
`endpoint()` returns the resulting numeric socket address. Statements, portals and cancel tokens retain the complete
endpoint. The default `Config::connect` is **unencrypted**. Use direct
remote addresses only over a separately protected, authenticated network.

`Config::password` copies 1–63 nonzero bytes and permits one PostgreSQL
cleartext password challenge on trusted IPv4 loopback. A configured password
with a non-loopback address fails before opening the socket. The client
does not authenticate the local server. Use only a trusted, isolated host
and a separate local password. Secrets are not zeroized. Unhandled
challenges return `UnsupportedAuth`. The default sends no password.

### Connection strings

Use `Config::parse(b"postgresql://postgres@[::1]:5432/app?connect_timeout=5")`
or `Config::parse(b"host=/run/postgresql dbname=app application_name='job runner'")`.
`parse_prefix(&bytes, len)` accepts a buffer prefix. Both URI schemes
(`postgresql` and `postgres`) decode percent escapes. Keyword values
support single quotes and backslash escapes. Unsupported settings and
malformed input return `InvalidConfig` with a byte position.

Choose numeric hosts, `localhost` (IPv4 loopback) or one Unix socket
directory. `hostaddr` takes numeric IPs. The client appends
`/.s.PGSQL.<port>` for a directory. Other options are `port`, `user`,
`dbname`, `password`, `application_name`, `options`, `connect_timeout`,
`sslmode` and `channel_binding`. A positive timeout in seconds covers
connection through startup, including authentication. Expiration returns
`Error::Io(-110)`. Zero disables the deadline.

`sslmode=require` and `verify-full` require the native verified connector,
as does `channel_binding=require`. The native connector refuses
`sslmode=disable`. Supply its hostname, CA file and SCRAM password
separately. A parsed password configures the local cleartext path above.
`channel_binding=prefer` permits plain SCRAM over verified TLS if PLUS
is unavailable. See [parsing and rejection tests](tests/config.rt).

### Ordered failover

Use `postgresql://localhost:5433,[::1]:5434/app?target_session_attrs=read-write`
or `host=localhost,::1 port=5433,5434 dbname=app target_session_attrs=read-write`.
One port applies to all addresses. A port list must have one entry per
host. Each decoded keyword value is limited to 108 bytes. URI host entries
are decoded separately. Choose up to eight IP endpoints. Unix sockets
cannot be mixed with IPs.

For a programmatic configuration, set the first address with `hostaddr`
or `hostaddr_v6` and append addresses with `add_endpoint`. Setting a new
first address clears the list. `port` sets every configured port.
`host_count()` and `for_host(index)` inspect candidates in order.

Every candidate gets its own connection deadline. The default `any`
accepts the first successful startup. `read-only` and `read-write`
check the server's `transaction_read_only` setting after authentication.
This tests session mode, not the privileges of a particular user.
The client advances on a session mismatch, I/O failure or EOF. Other
errors, including certificate and server authentication failures, stop
the attempt. If all candidates fail, the last error is returned.
The native connector uses the same verified hostname, CA and SCRAM policy
for every address. Statements and cancellation tokens remain bound to the
chosen backend. An established session never reconnects automatically.

### Unix sockets

For a trusted local server using peer or trust authentication, use
`config.connect_unix(b"/run/postgresql/.s.PGSQL.5432").await` with the full
absolute socket path. `connect_unix(&config, &path, len)` accepts a prefix.
Linux abstract names start with a zero byte. No TLS is negotiated and a
configured password is rejected. The socket address stays with the client,
prepared statements, portals and cancellation tokens. An out-of-band
cancellation reconnects to the same address.

Use the [crates-unix](crates-unix) manifest and supply an absolute socket
path on standard input. The test expects the default postgres user and
database, checks a prepared query and cancels a running query before
checking the connection again.

### Native TLS and SCRAM-SHA-256-PLUS

Use the optional `rokio_postgres_native` crate with OpenSSL 3. The ordinary manifest still requires no foreign library.

```rattle
let client = rokio_postgres_native::connect(
    &config, b"db.example.org", b"/etc/ssl/certs/ca-certificates.crt", &password,
).await;
```

Supply the trusted DNS identity independently of the numeric endpoint,
a PEM CA file and the exact password bytes. This entry point ignores
`Config::password`. It requires PostgreSQL SSLRequest acceptance, TLS
1.2 or newer, a certificate chain valid for the configured hostname,
and SCRAM with a verified server signature. It sends SNI.

`connect` prefers SCRAM-SHA-256-PLUS. It binds the exchange to the
verified leaf certificate of this connection using `tls-server-end-point`
(RFC 5929). If the offer includes only ordinary SCRAM-SHA-256, the client
signals binding support with the GS2 `y,,` header. For mandatory binding,
call `rokio_postgres_native::connect_plus` with the same arguments.
It returns `Error::Scram` when PLUS is absent. Neither connector retries
an unsuccessful PLUS exchange or falls back to plaintext, trust or
cleartext password authentication. An unavailable certificate digest
fails with `Error::Tls`.

Cancellation opens another verified TLS session to the original endpoint.
The returned `Client` supports the regular query and streaming methods.

Limits are 255 hostname bytes, 511 CA path bytes, 1–1024 password bytes,
2048-byte SCRAM messages and 4096–1000000 PBKDF2 rounds. Supply a
SASLprep-normalized password when applicable. The provider does not
implement SASLprep, client certificates or secret zeroization.
CA loading and password derivation are synchronous. The socket is
nonblocking. Wrap the connect future in a timeout. The connector uses
OpenSSL through Rattle's C ABI and has no independent security audit.

### Verified TLS and SCRAM through PgBouncer

An alternative deployment uses a trusted local PgBouncer in session mode.
Restrict the listener to the application and configure separate local and
upstream credentials. The following settings apply to the **upstream**
connection. Use a host matching the database certificate and a trusted CA.
Configure PostgreSQL to require `hostssl` and `scram-sha-256`. PgBouncer
needs the upstream password in its protected credential store.

```ini
[databases]
postgres = host=db.example.org port=5432 dbname=postgres user=app_backend

[pgbouncer]
listen_addr = 127.0.0.1
listen_port = 54923
pool_mode = session
auth_type = plain
auth_file = /etc/pgbouncer/users.txt
server_tls_sslmode = verify-full
server_tls_ca_file = /etc/pgbouncer/database-ca.pem
```

The local hop is still plaintext.
For the optional `crates-auth` integration test, use an isolated disposable
pool with these settings, a test backend user, and the synthetic local
user and password from [tests/auth.rt](tests/auth.rt). It exercises a
successful query, invalid credentials and rejection of remote password use.

## Supported operations

- `Config::new()` defaults to port 5432, user `postgres` and database `postgres`. Set `port`, `user`, `dbname` and `application_name`, then await `config.connect()` or `connect(&config)`. Startup names accept 1 to 63 nonzero bytes.
- `Params` supports `push` via `types::ToSql`, plus `int2`, `int4`, `int8`, `boolean`, `text`, `bytea`, typed `null(oid)` and `raw(oid, bytes, len)`. SQL stays separate from parameter bytes. Native integers, booleans, `f32` (FLOAT4), `f64` (FLOAT8), `u32` (OID) and `i8` (internal CHAR) use network-order binary encodings. `core::Option<T>` uses `SqlType` to preserve type checks for NULL on both write and read.
- `query_int4` and `wire::encode` keep the original one-parameter API with a 448-byte SQL limit.
- `query` returns owned `Rows`. Call `len` and `get(index)` to read each `Row`. Use `query_one` for exactly one result or `query_opt` for zero or one (`MaybeRow`). Cardinality mismatches return `Error::RowCount`.
- `query_scalar` requires exactly one column. Use `get::<i32>(index)` or another `FromSql` type on the result. `query_one_scalar` returns a single typed value. `query_opt_scalar` returns `MaybeScalar`, where absence means the query returned no rows. A NULL field still returns `Error::Null`.
- `prepare` asks PostgreSQL to infer types. `prepare_typed` accepts an array of parameter OIDs. Both return a named `Statement` with `param_count`, `params`, `columns`, `column_type` and `column_name`. Use the first `param_count()` entries of `params()`. Pass `&statement` to the usual query and execute methods. Bind checks parameter counts and exact OIDs before writing. Statements and portals carry their originating backend ID, private startup key and endpoint, so reusing a process ID alone cannot transfer a handle to a new session. Keep statements with their originating client. Call `close_statement(statement)` to release the server resource, or close the connection.
- `query_typed`, `query_typed_one`, `query_typed_opt` and `execute_typed` accept SQL bytes and `Params`. All SQL-byte queries already send their parameter OIDs in Parse, so these methods share that single-round-trip implementation.
- `Row` supports `column_index` by exact name, `column_type`, `is_null`, `try_get` via `types::FromSql`, explicit signed integer and bool accessors, and `bytes` into a caller-owned buffer. Indices start at zero. Type mismatches, SQL NULL and missing columns are distinct errors.
- `execute` returns the affected row count from CommandComplete. `batch_execute` runs trusted SQL through the simple-query protocol, discarding results. Never interpolate untrusted values into a batch.
- `simple_query` retains ordered `RowDescription`, `Row` and `CommandComplete` messages across multiple trusted statements. Use `messages.get(index)`, then `SimpleQueryRow::try_get(column, &mut buffer)` for the exact text bytes.

### Server settings and diagnostics

On an exclusive `Client`, `process_id()` returns the backend ID supplied
at startup (zero if absent). `parameter(b"server_version", &mut out)`
copies the current value from the latest server ParameterStatus messages.
It returns `Ok(Some(len))` on a match, `Ok(None)` for an unknown name,
or `Err(Error::Capacity(N))` when the output buffer is too small. Only
settings reported by the server appear here.

`last_db_error()` and `last_notice()` independently borrow the most recent
diagnostic of each kind. They survive successful queries and change when
the client reads another matching response. For a pipeline, inspect them
after draining the responses. Use the SQLSTATE on each returned error
to classify that operation. A `DbError` exposes `code()` and copies tagged
fields such as `message`, `detail`, `hint`, `constraint` and `table` into
caller buffers with the same optional length convention. Use `field(tag,
&mut out)` for other tags. Treat diagnostic text as sensitive data.
See [session tests](tests/session.rt).

### Typed fields and arrays

`Params::push`, `Row::try_get` and `Row::try_get_by_name` accept
`types::Uuid([u8; 16])`, `Date(i32)` in days since 2000-01-01 and
`Timestamp(i64)` or `TimestampTz(i64)` in microseconds since that epoch
(UTC for timestamptz). These preserve PostgreSQL's raw infinity values.
`Text<N>` accepts TEXT and VARCHAR on read and uses TEXT on write.
`Bytes<N>` carries arbitrary BYTEA data. Each owns its first `len()` bytes.

Use `Array<T, N>` for at most N elements in one dimension.
`push_null()` adds a NULL slot. `Option<Array<T, N>>` permits a NULL
array. `get(i)` uses zero-based indices even when `lower_bound()` differs
from 1. Empty arrays use the zero-dimensional encoding. The entire
parameter list still fits in 2048 bytes, including length headers.
An oversized array fails before modifying the list. See the
[typed round trips](tests/types.rt).

### Sharing a connection

On a synchronized client outside a transaction, call `into_shared()` to
obtain a `SharedClient` and a `Connection`. Poll `connection.run()` alongside
the handles on the same Rokio driver. The [integration test](tests/connection.rt)
uses `join`. Handles can be cloned and support `query`, `query_one`,
`query_opt`, `execute`, `query_prepared` and `cancel_token`.

The driver batches ready requests up to 16 exchanges or 4,096 encoded
bytes, without waiting for the batch to fill. It drains the batch before
taking another. Each response uses the buffered row limits. Canceling a
caller discards its reply and leaves accepted SQL running. Dropping the
last handle lets the driver drain and return `ConnectionStats`. A terminal
transport error shuts down the driver. Pending callers whose reply
channels close return `NotReady`. Session state is shared. Keep transactions
and interactive streaming on an exclusive client.

### Pipelining

Use `client.pipeline()` or `tx.pipeline()` to queue independent extended
queries. The builder accepts SQL bytes or a named statement and its
parameters. A failed addition leaves the earlier entries intact.
`send().await` writes the queued bytes before it reads any response.
The API is explicit because each client still has a single mutable borrower.

```rattle
use core::Option::Some;
use rokio_postgres::{Client, Error, Params};

async fn pair(client: &mut Client) -> Result<(), Error> {
    let p = Params::new();
    let mut batch = client.pipeline();
    if let Err(e) = batch.query(b"SELECT 1", &p) { return Err(e); }
    if let Err(e) = batch.query(b"SELECT 2", &p) { return Err(e); }
    let mut results = match batch.send().await {
        Ok(r) => r,
        Err(e) => return Err(e),
    };
    while let Some(reply) = results.next().await {
        match reply {
            Ok(rows) => { let count = rows.rows_affected(); }
            Err(e) => {
                if let Err(later) = results.finish().await { return Err(later); }
                return Err(e);
            }
        }
    }
    Ok(())
}
```

Each query includes its own Sync. The client counts one ReadyForQuery per
entry, including failures. See [PostgreSQL message flow](https://www.postgresql.org/docs/current/protocol-flow.html#PROTOCOL-FLOW-PIPELINING).
Outside a transaction, later queries can succeed after a SQL error. Inside
a transaction, the server's failed transaction rules still apply.
A pipeline does not make a group of statements atomic.

- `next().await` returns the next ordered `Option<Result<Rows, Error>>`.
  Inspect `rows_affected()` for write statements. A pending read can be
  canceled and retried on the same response object.
- `remaining()` counts undelivered responses. `finish().await` discards
  the remaining rows and reports the first error in the unread suffix.
  A terminal I/O or framing error takes precedence.
- Dropping an unsent builder sends nothing. Dropping responses before
  the last synchronization leaves the connection unavailable. An empty
  pipeline performs no I/O.

### Transactions

- `transaction` returns a guard that exclusively borrows the client and offers the same query and execution methods. Await `commit` or `rollback` to release locks promptly. If a guard is dropped, the next request on the client rolls back first. An attempted commit after a server error rolls back and returns `TransactionAborted`. Avoid manual transaction control inside a guard.
- `build_transaction()` lets you set `isolation_level`, `read_only` and `deferrable` before awaiting `start()`. Use `transaction()` on a guard to open a nested transaction or `savepoint(b"name")` for an explicit name. Nested commit releases the savepoint. Nested rollback restores it and then releases it. A parent recovers dropped children before its next operation, even after an SQL error.

### Streaming and cancellation

- `simple_query_raw` on a client or transaction streams the same ordered text messages. Await `next()` for `Result<core::Option<SimpleQueryMessage>, Error>`. Each message owns its data. Read to `Ok(None)` or call `finish().await` to discard unread messages and report any later server error. Dropping an unfinished stream leaves the client unavailable. Use trusted SQL only.
- `query_raw` accepts SQL bytes or a prepared statement and returns a `RowStream`. Await `next()` until `MaybeRow::None`, then inspect `rows_affected()`. Use `finish()` to discard the remaining rows and get the count. Check errors when consuming the stream because PostgreSQL can reject the query after the initial write. Dropping an unfinished stream prevents client reuse. `query_typed_raw` accepts SQL bytes and `Params`. `execute_raw` drains the stream and returns the count.
- For server-side pagination, use `tx.bind(&statement, &params)` and `tx.query_portal(&portal, max_rows)`. PostgreSQL retains the cursor between calls. Use page sizes from 1 to 64, with a smaller size for wide rows. Zero asks PostgreSQL for all remaining rows. Stop on a short page, then call `tx.close_portal(portal)` or end the transaction. To stream an entire page without collecting it, use `query_portal_raw`.
- `copy_in` and `copy_out` use one trusted COPY statement and stream raw payloads. For input, await `sink.send(&bytes, len)` for each chunk, then await `sink.finish()` for the row count. `sink.abort()` sends CopyFail and returns PostgreSQL's database error after synchronization. For output, await `stream.next(&mut buffer)` until `CopyChunk::Done(count)`. `CopyChunk::Data(len)` gives the number of bytes written. A short buffer returns `Capacity` and preserves the pending chunk for retry. Dropping either stream before synchronization prevents client reuse.
- Take a `cancel_token()` before borrowing a client or transaction for a long query. Its `cancel_query()` opens a separate socket to the original endpoint and requests cancellation. Check the original query result for SQLSTATE 57014. Cancellation can race completion. Dropping a query future does not send a cancellation request. `check_connection()` sends an empty simple query and waits for ReadyForQuery.

### Notifications

Issue `LISTEN` with trusted SQL via `batch_execute`. The client queues notifications that arrive while it reads a response. Call `try_notification()` for a buffered notification or `Error::NoNotification`. Await `next_notification()` to read from the socket when the queue is empty. Each `Notification` exposes `process_id()` and copies the exact channel and payload bytes into caller buffers. Canceling a pending read leaves the connection unavailable.

See the runnable examples in [mixed parameters](tests/advanced.rt), [prepared statements](tests/prepared.rt), [nested transactions](tests/nested.rt), [text messages](tests/text.rt), [server-side cursors and cancellation](tests/portal.rt), [COPY](tests/copy.rt), [streaming rows and scalars](tests/streaming.rt), and [notifications](tests/notify.rt).

## Typed binary COPY

Use [binary_copy](src/binary_copy.rt) with PostgreSQL's
[binary COPY format](https://www.postgresql.org/docs/current/sql-copy.html#SQL-COPY-FILE-FORMATS).
Pass the PostgreSQL type OIDs in column order. The binary file carries
field lengths and values, so the caller must supply the actual column types.

```rattle
use rokio_postgres::{Client, Error, Params};
use rokio_postgres::binary_copy::BinaryCopyInWriter;
use rokio_postgres::types::{INT4, TEXT};

async fn insert(client: &mut Client, values: &Params) -> Result<u64, Error> {
    let sink = match client.copy_in(b"COPY notes FROM STDIN (FORMAT BINARY)").await {
        Ok(s) => s, Err(e) => return Err(e),
    };
    let mut writer = match BinaryCopyInWriter::new(sink, &[INT4, TEXT]) {
        Ok(w) => w, Err(e) => return Err(e),
    };
    if let Err(e) = writer.write(values).await { return Err(e); }
    writer.finish().await
}
```

A writer checks the arity and OIDs of each `Params` before writing.
Correct a rejected row and retry, or call `abort()`. Always call
`finish()` to send the trailer and obtain the row count, even for zero rows.

For output, wrap a binary `copy_out` stream in
`BinaryCopyOutStream::new(stream, &[INT4, TEXT])` and await `next()`
through `MaybeRow::None`. `BinaryCopyOutRow` uses the owned `Row` API with
numeric columns only. The incremental `binary_copy::Decoder` also works
without a socket. Feed each byte to `push`, consume each ready tuple with
`take_row`, and call `finish` to require a complete trailer.

Construction checks binary mode and the number of columns. A failed
constructor consumes the unfinished stream, so reconnect on that error.
Use 1 to 16 columns and at most 4,089 bytes of lengths and payload per
decoded row. Writer rows use the smaller `Params` limit. The
[tests](tests/binary_copy.rt) cover empty transfers, 150 rows, null
versus empty fields, type errors, header extensions and malformed data.

## Protocol and limits

The [encoder](src/packet.rt) sends Parse, Bind, Describe, Execute and Sync for an unnamed [extended query](https://www.postgresql.org/docs/current/protocol-flow.html#PROTOCOL-FLOW-EXT-QUERY). Named statements use Parse, Describe and Sync once. Repeated executions start with Bind. The [decoder](src/wire.rt) accepts fragmented frames. The client borrows the socket exclusively until ReadyForQuery. Server errors drain through synchronization before returning `Error::Database` with the five SQLSTATE bytes. `Error::code` exposes those bytes. I/O errors preserve the signed Linux error code.

| Resource | Limit |
| --- | --- |
| Pipeline | 16 extended queries sharing 4,096 encoded request bytes |
| SQL | 1,536 bytes without embedded NULs |
| Parameters | 16 values sharing 2,048 bytes including four length bytes per value |
| Savepoints | 15 nested levels. Active names must be distinct and use 1 to 63 ASCII letters, digits or underscores |
| Streamed simple query | 16 columns and 4,096 bytes for names and field data per row. No total message limit |
| Collected simple query | 64 messages sharing 4,096 bytes, including all frame headers |
| COPY | 4,091 payload bytes per frame. The stream can span any number of frames |
| Notification backlog | 4,096 bytes including frame headers. Overflow makes the connection unavailable |
| Session settings | 4,096 bytes for all current names, values and terminators. Overflow makes the connection unavailable |
| Diagnostics | One error and one notice, each up to the frame limit |
| Row stream | 16 columns and 4,096 bytes for names, field lengths and values per row |
| Incoming frame | 4,096 bytes including header and tag |
| Collected extended query result | 16 columns, 64 rows, 4,096 bytes for names, field lengths and values |

These buffers also apply to `execute` when a statement returns rows. A row-count or result-byte overflow drains to ReadyForQuery and returns `Error::Capacity`. A frame or column overflow, cancellation during I/O, EOF, malformed reply or transport failure makes the client unavailable. Drop it and reconnect. Large chains of awaits can exhaust the stack. The tests drive separate operation groups on the same client with `block_on`.

The shared driver batches independent requests that are ready together.
It cannot accept another batch while reading the current batch's responses.
No tracing or error-reporting library is required.

## Tests

[Text streaming tests](tests/text.rt) read 500 rows, switch descriptions
between statements, drain errors and exercise transaction and drop behavior.
For transport-free tests, use `wire::Decoder::text_stream()`, feed up to
one frame at a time, and call `take_text()` whenever `text_ready()` is true
before feeding additional bytes. The focused theorem and typing checks
for `wire-valid_text` cover the permitted text tags and description state.
They leave frame parsing, I/O and connection recovery to separate checks.

The [pipeline tests](tests/pipeline.rt) exercise ordered results, prepared
parameters, error recovery, transaction rollback, capacity, cancellation
and connection reuse.

The [test entry point](tests/main.rt) checks the wire codec first. Press Enter
or supply an empty input stream for wire tests alone. For the full suite,
supply the decimal port of a disposable local PostgreSQL instance on stdin
followed by a newline. Use an isolated cluster with trust authentication on
IPv4 loopback, a postgres user and a postgres database. The tests create
tables and exercise transactions. The expected progress markers are `QTD`.

The integration checks cover mixed binary values, integer boundaries, SQLSTATE 22012, NULL, cardinality, affected counts, recovery after overflow, transaction commit, explicit and deferred rollback, failed-child recovery, transaction isolation and access settings, parameter inference, prepared statement reuse and cleanup, text messages, scalar decoding, streamed rows across buffer boundaries, LISTEN/NOTIFY between two local clients, cursor pagination, COPY in both directions, cancellation via PostgreSQL, progress of a separate Rokio timer during `pg_sleep`, and refusal to reuse a canceled stream.

## Build and test

Use the [self-hosted Rattle compiler at 3237c1496](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle#building-from-source) on `PATH`. Check out [Rokio](https://github.com/KiwiPopLLC/rokio) beside this repository as `../rokio`. The [test manifest](crates) uses its bootstrap core, syscall declarations and runtime.

Run from the repository root in Bash. The executable targets x86-64 Linux.

```bash
manifest=crates
mapfile -t inputs < <(sed 's/ /=/; s/ /,/g' "$manifest")
rattle build --unproved --library-crates core,os --crate-name app --output ./test-app "${inputs[@]}"
```

Run `./test-app` on x86-64 Linux or `qemu-x86_64-static -cpu max ./test-app` on ARM64 Linux. Use empty stdin for the wire tests or pipe the disposable cluster’s port into the program for the full suite. A successful test exits with zero. This build skips proofs. Use trusted local inputs only.


### Native integration test

Install a C linker and OpenSSL 3 development libraries. With the compiler
on PATH, run these Bash commands from this repository to build [the native
fixture](tests/native.rt). All application code is Rattle. The system
linker resolves the OpenSSL imports for the hosted image.

```bash
set -e
out=$(mktemp -d)
compiler=rattle
libs=core,os
objects=()
exports=()
while read -r crate root deps; do
  params=(--crate-name "$crate" --library-crates "$libs")
  direct=()
  for dep in $deps; do direct+=(--interface "$out/$dep.rti" --codegen-interface "$out/$dep.rtc"); done
  "$compiler" interface "${params[@]}" "${direct[@]}" --output "$out/$crate.rti" --codegen-output "$out/$crate.rtc" "$root"
  "$compiler" bodies "${params[@]}" "${direct[@]}" --output "$out/$crate.rtb" --export-output "$out/$crate.rtg" "$root"
  "$compiler" object "${params[@]}" --output "$out/$crate.rto" "$out/$crate.rtb" "${exports[@]}"
  objects+=("$out/$crate.rto")
  exports+=("$out/$crate.rtg")
done < crates-native
"$compiler" imports --crate-name app --output "$out/imports.o" "${objects[@]}"
cc "$out/imports.o" -lssl -lcrypto -o "$out/image"
"$compiler" link --unproved --crate-name app --output "$out/test" --image "$out/image" "${objects[@]}"
```

Run `"$out/test"` from a directory containing `test-ca.pem`, the CA for
a disposable PostgreSQL server with a certificate for `localhost`.
Listen on 127.0.0.1 and ::1 port 54921. Require `hostssl` with
`scram-sha-256` on both. Set the isolated test role `postgres` to the
synthetic password in the fixture. The test checks a hostname mismatch,
SQLSTATE 28P01, mandatory PLUS over IPv6, the session's `pg_stat_ssl` row, encrypted cancellation
with SQLSTATE 57014 and connection reuse. Success exits zero.

To exercise a SCRAM-only server, substitute `crates-native-fallback` for
`crates-native` in the same build. Use an isolated PgBouncer 1.24
listener at 127.0.0.1 port 54924, `client_tls_sslmode = require`, the
localhost certificate and key, and `auth_type = scram-sha-256`. Use the
test user from [the fallback fixture](tests/native_fallback.rt) and a
working postgres database mapping. Run from the directory with
`test-ca.pem`. The test checks that strict mode refuses the offer and
the default connector authenticates and runs a query.

### Formal checks

After checking contracts in the dependency order in `crates-native`,
pass `--only mechanism --antt Lib.antt=native/proofs/Lib.antt` to the
native crate's theorem step and run typing with the dependencies'
contracts. The focused checks use Rattle `3237c1496` and
`--max-type-depth 12`. The [selection contracts](native/mechanism.rt)
cover PLUS preference, strict rejection and the RFC 5929 digest mapping.
The full theorem remains open. The checks do not establish the OpenSSL
FFI contracts, TLS handshake or SCRAM transcript correctness.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
