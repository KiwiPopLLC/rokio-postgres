# rokio-postgres

An experimental asynchronous PostgreSQL client for [Rattle](https://github.com/anthropics/rattle) on [Rokio](https://github.com/KiwiPopLLC/rokio). The API follows [tokio-postgres](https://docs.rs/tokio-postgres/latest/tokio_postgres/) where Rattle's bootstrap core permits it. The default client drives its own transport. The [shared client](#share-a-session-across-tasks) pipelines independent requests through a separate connection task.

[tokio-postgres compatibility and remaining differences](PARITY.md)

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

Use a disposable local cluster with trusted local users. By default, connections use Unix sockets or IPv4 or IPv6 loopback. [Network mode](#trusted-network-connections) is opt-in. All transports use protocol 3.0. By default the server must return immediate AuthenticationOk. For verified TLS and password authentication, see [the OpenSSL adapter](openssl/README.md). Only use an isolated database configured for this test.

## Supported operations

- `Config::new()` defaults to port 5432, user `postgres` and database `postgres`. Set `port`, `user`, `dbname` and `application_name`, then await `config.connect()` or `connect(&config)`. Startup names accept 1 to 63 nonzero bytes.
- `Params` supports `push` via `types::ToSql`, plus `int2`, `int4`, `int8`, `boolean`, `text`, `bytea`, typed `null(oid)` and `raw(oid, bytes, len)`. SQL stays separate from parameter bytes. Native integer and bool values use network-order binary encodings.
- `query_int4` and `wire::encode` keep the original one-parameter API with a 448-byte SQL limit.
- `query` returns owned `Rows`. Call `len` and `get(index)` to read each `Row`. Use `query_one` for exactly one result or `query_opt` for zero or one (`MaybeRow`). Cardinality mismatches return `Error::RowCount`.
- `query_scalar` accepts an empty result. Each returned row must have exactly one column. Use `get::<i32>(index)` or another `FromSql` type on the result. `query_one_scalar` returns a single typed value. `query_opt_scalar` returns `MaybeScalar`, where absence means the query returned no rows. Reading SQL NULL into a non-nullable type returns `Error::Null`. The single-row forms check row count before column count.
- `prepare` asks PostgreSQL to infer types. `prepare_typed` accepts an array of parameter OIDs. Both return a named `Statement` with `param_count`, `params`, `columns`, `column_type` and `column_name`. Use the first `param_count()` entries of `params()`. Pass `&statement` to the usual query and execute methods. Bind checks parameter counts and compatible OIDs before writing. Statements and portals carry their originating backend ID, private startup key, address family and port, so reusing a process ID alone cannot transfer a handle to a new session. Keep statements with their originating client. Call `close_statement(statement)` to release the server resource, or close the connection.
- `query_typed`, `query_typed_one`, `query_typed_opt` and `execute_typed` accept SQL bytes and `Params`. All SQL-byte queries already send their parameter OIDs in Parse, so these methods share that single-round-trip implementation.
- `Row` supports `column_index` by exact name, `column_type`, `is_null`, `try_get` via `types::FromSql`, explicit signed integer and bool accessors, and `bytes` into a caller-owned buffer. Indices start at zero. Type mismatches, SQL NULL and missing columns are distinct errors.
- `execute` returns the affected row count from CommandComplete. `batch_execute` runs trusted SQL through the simple-query protocol, discarding results. Never interpolate untrusted values into a batch.
- `simple_query` retains ordered `RowDescription`, `Row` and `CommandComplete` messages across multiple trusted statements. Use `messages.get(index)`, then `SimpleQueryRow::try_get(column, &mut buffer)` for the exact text bytes.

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

- `query_raw` accepts SQL bytes or a prepared statement and returns a `RowStream`. Await `next()` until `MaybeRow::None`, then inspect `rows_affected()`. Use `finish()` to discard the remaining rows and get the count. Check errors when consuming the stream because PostgreSQL can reject the query after the initial write. Dropping an unfinished stream prevents client reuse. `query_typed_raw` accepts SQL bytes and `Params`. `execute_raw` drains the stream and returns the count.
- For server-side pagination, use `tx.bind(&statement, &params)` and `tx.query_portal(&portal, max_rows)`. PostgreSQL retains the cursor between calls. Use page sizes from 1 to 64, with a smaller size for wide rows. Zero asks PostgreSQL for all remaining rows. Stop on a short page, then call `tx.close_portal(portal)` or end the transaction. To stream an entire page without collecting it, use `query_portal_raw`.
- `copy_in` and `copy_out` use one trusted COPY statement and stream raw payloads. For input, await `sink.send(&bytes, len)` for each chunk, then await `sink.finish()` for the row count. `sink.abort()` sends CopyFail and returns PostgreSQL's database error after synchronization. For output, await `stream.next(&mut buffer)` until `CopyChunk::Done(count)`. `CopyChunk::Data(len)` gives the number of bytes written. A short buffer returns `Capacity` and preserves the pending chunk for retry. Dropping either stream before synchronization prevents client reuse.
- Take a `cancel_token()` before borrowing a client or transaction for a long query. Its `cancel_query()` opens a separate socket to the same selected endpoint and requests cancellation. Check the original query result for SQLSTATE 57014. Cancellation can race completion. Dropping a query future does not send a cancellation request. `check_connection()` sends an empty simple query and waits for ReadyForQuery.

### Notifications

Issue `LISTEN` with trusted SQL via `batch_execute`. The client queues notifications that arrive while it reads a response. Call `try_notification()` for a buffered notification or `Error::NoNotification`. Await `next_notification()` to read from the socket when the queue is empty. Each `Notification` exposes `process_id()` and copies the exact channel and payload bytes into caller buffers. Canceling an idle notification wait preserves the connection. A later wait or query first finishes any partially received asynchronous frame. Cancellation after sending a query still requires the response to be drained or the connection discarded.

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
| Simple query result | 64 messages sharing 4,096 bytes, including all frame headers |
| COPY | 4,091 payload bytes per frame. The stream can span any number of frames |
| Notification backlog | 4,096 bytes including frame headers. Overflow makes the connection unavailable |
| Row stream | 16 columns and 4,096 bytes for names, field lengths and values per row |
| Incoming frame | 4,096 bytes including header and tag |
| Collected extended query result | 16 columns, 64 rows, 4,096 bytes for names, field lengths and values |

For `execute`, `execute_raw` and `execute_typed`, the decoder validates
one row at a time and returns the count from CommandComplete. Use these
methods for large writes with `RETURNING` when you only need the count.
Individual rows and frames must still fit. For collected queries, a
row-count or result-byte overflow drains to ReadyForQuery and returns
`Error::Capacity`. On the exclusive client, a frame or column overflow, cancellation during I/O, EOF, malformed reply or transport failure makes the client unavailable. Drop it and reconnect. Large chains of awaits can exhaust the stack. The tests drive separate operation groups on the same client with `block_on`.

## Share a session across tasks

Use `driver::connect(&config).await` or call `into_driver()` on a
synchronized client with no outstanding transaction guard or rollback.
The latter also accepts clients connected through custom transports.
Use a Rokio revision with `rokio::future::merge`. The [compiled
example](tests/driver.rt) runs the connection on a separate task.

```rattle
use rokio_postgres::{driver, Config, Error, Params};

async fn concurrent(config: &Config) -> Result<(), Error> {
    let (client, connection) = match driver::connect(config).await {
        Ok(pair) => pair, Err(e) => return Err(e),
    };
    let handle = rokio::task::spawn(connection);
    let result = queries(client).await;
    match handle.await {
        Ok(Ok(())) => result,
        Ok(Err(e)) => Err(e),
        Err(_) => Err(Error::NotReady),
    }
}

async fn queries(client: driver::Client) -> Result<(), Error> {
    let params = Params::new();
    let (a, b) = rokio::join!(
        client.query_one(b"SELECT 1", &params),
        client.query_one(b"SELECT 2", &params));
    if let Err(e) = a { return Err(e); }
    if let Err(e) = b { return Err(e); }
    Ok(())
}
```

Keep polling the connection while callers await replies. Clone the
client to move it into another task on the same driver. The connection
sends requests in first-poll order. Each pending caller owns a reply
channel. The request queue grows with demand, so bound concurrency in
the application. Up to 16 requests can be on the wire at once, each
with a separate 4,096-byte packet. PostgreSQL executes them in order.

Use `prepare`, `prepare_typed`, `query`, `query_one`, `query_opt`,
`execute`, `execute_raw`, `batch_execute` and `check_connection` through
shared borrows.
The shared client also accepts `query_scalar`, `query_one_scalar` and
`query_opt_scalar` with SQL or a prepared statement. For SQL with
parameter OIDs in `Params`, use `query_typed`, `query_typed_one`,
`query_typed_opt` or `execute_typed`. All use the same request queue.
The 64-row limit applies to collected results. See the [concurrent examples](tests/driver.rt).

Use `close_statement` when finished. Dropping a request after submission
discards its reply. The SQL still runs and any prepared statement stays
on the server until closed or disconnected. A cancellation token targets
the currently executing command on the entire session.

To receive notices and notifications, run a loop over
`connection.next_message().await` in place of spawning the connection
directly. Polling the connection as a future discards those messages.
Dropping the last client drains queued work and sends Terminate. Await
the driver handle to observe transport errors. A fatal error closes the
queue and unfinished callers receive `Error::NotReady`. Keep the
exclusive client for transactions, COPY, portals and simple-query streams.

### Stream rows on the shared driver

Use `driver::Client::query_raw` with SQL or a prepared statement, or
`query_typed_raw` with SQL and parameter OIDs from `Params`. Both return
an owned `driver::RowStream`. The connection task must keep running.
For example, with the shared client already connected, consume a large
result without building a collection.

```rattle
use rokio_postgres::{driver, Error, MaybeRow, Params};

async fn count(client: &driver::Client) -> Result<u64, Error> {
    let params = Params::new();
    let mut rows = match client.query_raw(b"SELECT generate_series(1,1025)", &params).await {
        Ok(stream) => stream, Err(e) => return Err(e),
    };
    loop {
        match rows.next().await {
            Ok(MaybeRow::Some(_)) => {},
            Ok(MaybeRow::None) => return rows.rows_affected(),
            Err(e) => return Err(e),
        }
    }
}
```

The regular stream opens after BindComplete. The typed stream waits for
the description or NoData. A server error before opening fails the query
future. Later errors arrive through `next()` after any preceding rows.
`rows_affected()` returns `Error::NotReady` until successful exhaustion.
Use `finish().await` to discard remaining rows and return the count.

The driver queues up to eight rows and recovers four slots at a time.
It can keep writing queued requests while a reader is slow. Responses
arrive in order, so waiting for a later query before consuming a large
earlier stream can stall both. Poll the reader concurrently as in
[the shared driver tests](tests/driver.rt), finish it, or drop it.
Dropping a pending `next()` leaves the stream usable. Dropping the stream
lets the driver discard its remaining response through ReadyForQuery.
The server still executes the SQL. Each row retains the usual 16-column
and 4,096-byte limits. The 64-row collection limit does not apply.

## Tests

Build `crates-driver` the same way as `crates`. Empty input runs the
one-byte transport tests. A decimal port also runs the live driver checks.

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

Set startup options with `config.options(b"-c jit=off")`. The configuration
getters for user, database name, application name and options return the
backing byte array and valid prefix length. Each setting accepts 1–63
non-NUL bytes. Unset optional settings have length zero.

`Params::push` and `Row::try_get` support binary `f32`, `f64` and `u32`
(PostgreSQL OID). Use `core::Option<T>` for nullable reads. Named reads
with `try_get_named` prefer an exact match and fall back to the first
ASCII case-insensitive match.

## Build and test

Keep a sibling `rokio` checkout for the runtime.

Use the [self-hosted Rattle compiler at 3237c1496](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle#building-from-source)
on x86-64 Linux. Put its `rattle/build` directory on `PATH` and run these
commands in Bash from the repository root.

```bash
manifest=crates
mapfile -t inputs < <(sed 's/ /=/; s/ /,/g' "$manifest")
rattle build --unproved --crate-name app --output ./test-app \
    --library-crates core,os "${inputs[@]}" && ./test-app
```

A successful test exits with zero. This build skips proofs. Use trusted
local fixtures only.

`Params::push` accepts `Option<T>` for the built-in binary scalar types. `None` binds a typed SQL NULL using `SqlType::oid`, even when the SQL supplies no cast.

`Row::raw_size_bytes` includes each field's four-byte length and payload. `Error::sql_state` exposes the five-byte database code as `error::SqlState` for comparison with named constants using `equals`. Extension codes round-trip unchanged. `Error::code` remains available.

`Config::from_str` parses local keyword/value pairs with ASCII whitespace, single quotes and backslash escapes. It accepts local host, hostaddr and port lists, load_balance_hosts, user, dbname, application_name, options, password, sslmode, sslnegotiation and channel_binding. Values must occupy 1 to 63 bytes. Unknown keys and incompatible endpoint counts return `InvalidConfig` with the byte offset.

### Server parameters

`Client::parameter(b"application_name", &mut out)` copies the latest
value received in a PostgreSQL ParameterStatus message. It returns
`Ok(Some(len))` for a reported value and `Ok(None)` for an unknown name.
A short destination returns `Error::Capacity` without copying a prefix.
The borrowed `Connection::parameter` reads the same cache. Updates are processed as messages
are read. The cache holds 4096 bytes of names and values including both
terminators per pair. Replacing a value reclaims its storage.

### One-dimensional SQL arrays

Bind a fixed array with `params.push(&[1i32, 2i32])`, use it in
`SELECT 2 = ANY($1), $1`, and read the second column with
`row.try_get::<[i32; 2]>(1)`. The element types are bool, i8, i16, i32, i64,
u32 (OID), f32 and f64. An empty array and SQL NULL are distinct.
Use `core::Option<[i32; 2]>` for a nullable column.

For nullable elements, bind an array of `core::Option<T>` and pass a
mutable output array of the same type to `row.nullable_int4_array`
or its int2, int8, oid, bool, float4 or float8 counterpart. Discard
the output on error. Reading NULL as a scalar returns `Error::Null`.

Unlike Rust's Vec, these arrays require an exact length. A length mismatch
returns `Error::Capacity`. Multidimensional input returns `Error::Protocol`.
The existing parameter budget includes 20 bytes per array plus four bytes
per element and the non-null payloads.

Use `types::Text::<32>::new(b"hello")` for a text value of up to 32
bytes and `types::Bytea::<32>::new(b"hello")` for binary data. Both
implement ToSql and FromSql individually and in fixed-length arrays.
Read the first `len()` bytes of `bytes()`. Text binds as TEXT and can
also read VARCHAR. It uses the connection encoding and relies on the
server for validation. Bytea preserves arbitrary bytes including zeros.

Use `row.nullable_text_array` or `row.nullable_bytea_array` for arrays
with NULL elements. Each element has the same byte capacity but its own
length. Empty values are distinct from NULL. A value too large for its
slot returns `Error::Capacity`. See [live examples](tests/advanced.rt).

### Server diagnostics

After an exchange returns `Error::Database(code)`, inspect
`client.as_db_error()` before starting the next exchange. The same
accessor is available on `Transaction`, `PipelineResponses` and the
wire `Decoder`. It returns `core::Option<&error::DbError>`. Each decoder
retains up to one 4096-byte ErrorResponse. Existing errors continue to
own just the five-byte SQLSTATE. Unlike tokio-postgres, diagnostic
fields borrow the exchange, so copy any needed data before advancing
a pipeline or reusing the client. A local validation failure before
sending a query does not start a new exchange.

`code()` returns a typed SQLSTATE. `message()` and `severity()` return
byte views with `len`, `is` and `copy_to`. These are empty for synthetic
frames containing only a code. `parsed_severity()` reads the unlocalized
severity. Optional fields include `detail`, `hint`, `where_`, `schema`,
`table`, `column`, `datatype`, `constraint`, `file`, `line` and `routine`.
`position()` distinguishes original SQL from a server-generated query.
The decoder preserves server values without converting positions to byte
offsets. Diagnostic text can contain query data. Avoid logging it blindly.

### Streaming simple queries

Both `Client` and `Transaction` expose `simple_query_raw(sql).await`.
Use trusted SQL only. Each `SimpleQueryStream::next().await` returns
`Result<core::Option<SimpleQueryMessage>, Error>`. Row descriptions,
text rows and command counts arrive in statement order. An empty query
returns `CommandComplete(0)`. A later statement can fail after earlier
rows have been delivered.

The streaming decoder reuses storage after each message, so it can exceed
the collected result's 64-message limit. A live row description and the
current frame must fit together in 4,096 bytes. Read through None or
call `finish().await` to discard remaining messages and check for errors.
A server error is drained through ReadyForQuery. Dropping the stream
early leaves this client unavailable for reuse. See the
[live stream tests](tests/text.rt).

### Connection URLs

`Config::from_str` accepts `postgres://` and `postgresql://` URLs such as
`postgresql://postgres@localhost:5432/postgres?application_name=job%20runner`.
The local client maps localhost directly to 127.0.0.1. With an IPv6-capable
Rokio checkout, use `postgresql://postgres@[::1]:5432/postgres`,
`host=::1` or `config.host(b"::1")` to select IPv6. In local mode the only accepted TCP host
spellings are `localhost`, `127.0.0.1` and `::1`. Use `config.endpoint()`
for TCP settings. A nonempty `config.get_host_path()` takes priority.

For Unix-domain sockets, use `config.host_path(b"/run/postgresql")`,
`host=/run/postgresql` or `postgresql:///postgres?host=%2Frun%2Fpostgresql`.
Supply a trusted absolute directory of at most 63 bytes. The client joins
it with `.s.PGSQL.` and the decimal port for both sessions and cancellation.
A single directory has no implicit TCP fallback. Prepared statements and
portals also check the directory. Relative paths are unsupported.
These builds require Rokio with `SocketAddr::from_pathname_prefix`.

To test Unix sockets, run the binary in the server's filesystem namespace
with `u5432` on standard input. This mode uses `/run/postgresql`, checks
that PostgreSQL reports a null client IP, pages through a cursor, cancels
a query and reuses the connection. Replace 5432 with the server port.

To exercise IPv6, give the test binary `v5432` on standard input, replacing
5432 with the disposable server's IPv6 loopback port. This mode checks the
client address reported by PostgreSQL, paged reads, cancellation and reuse.
Use the decimal port alone for the full IPv4 suite.

The path names
the database. A query can supply any supported keyword. Repeated scalar
settings use the last value. Use one list per host or port setting.

URL components use percent escapes. A plus sign stays literal. Port
numbers use plain decimal digits. A password in a keyword, URI user info
or query parameter requires the [SCRAM provider](openssl/README.md).
Remote TCP hosts in local mode, fragments, raw whitespace, malformed escapes and decoded
NUL bytes return `InvalidConfig` with an input offset. See [URL cases](tests/wire.rt) and the
[live startup check](tests/advanced.rt).

### Column metadata

`Row`, `Rows` and `Statement` expose `column(index)` even when a result
has no data rows. The borrowed `Column` copies its name into a caller
buffer with `name(&mut out)`. `type_()` returns the PostgreSQL type OID.
`table_oid()` and `column_id()` return optional table and signed attribute
identifiers. Computed values usually have neither. System attributes
can have negative IDs. `type_modifier()` is the signed server value.

Use `Column::builtin_type()`, `Statement::param_type(index)` or
`types::Type::from_oid(oid)` for built-in type metadata. For example,
`Type::INT4_ARRAY.kind()` returns `Kind::Array(element)` with
`element.oid() == Type::INT4.oid()`. The descriptor exposes `name()`
and `schema()` as static strings. `kind()` returns a value and identifies
simple types, pseudo-types, arrays, ranges and multiranges. Both range
kinds point to the scalar subtype.

Unrecognized OIDs and out-of-range parameter indices yield `None`.
Use `param_count()` to check bounds. The original raw OIDs remain
available through `Column::type_()` and `Statement::params()`, including
for database-specific types. Catalog entries describe metadata independently
of which binary codecs are available.

For database-specific types, call `client.describe_types(&stmt).await`
after preparing a statement. For a single OID from a row, call
`client.resolve_type(oid).await`. Both methods also work on transactions.
Each returns an owned `types::TypeCatalog` containing only custom types.
Built-in OIDs require no query and still use `Type::from_oid`.

* `catalog.get(oid)` returns a custom descriptor with its name, schema,
  OID, kind and member count. Names use `Text<63>` in the client encoding.
* Follow the OID in `CustomKind::Array`, `Domain` or `Range` to the
  element, base or subtype. Dependencies are included once per snapshot.
* Read enum labels with `catalog.variant(oid, index)` in PostgreSQL sort
  order. For a composite, `catalog.field(oid, index)` returns a field
  with `name()` and `type_()`. Indices start at zero and skip dropped
  attributes.

A snapshot holds 32 custom types and 64 total enum labels and composite
fields. Each catalog query also has the normal collected result limits.
An absent OID returns `Error::RowCount(0)`. A capacity error discards the
partial snapshot. Queries require PostgreSQL 9.2 or later and run in the
current transaction context. Refresh explicitly after DDL. Previously
returned snapshots keep their original contents. See the
[transaction and capacity tests](tests/metadata.rt).

Use `row.columns()` or `rows.columns()` for a double-ended cursor with
`len`, `next` and `next_back`. `Statement::columns()` retains its existing
count result, with `column_iter()` for traversal. Binary COPY rows lack
a RowDescription, so their names are empty, origins are absent and
modifiers default to -1. See [the live metadata tests](tests/prepared.rt)
and [the fragmented response test](tests/wire.rt).

### Typed JSON and JSONB

The optional `rokio_postgres_json` crate in [crates-json](crates-json)
depends on sibling Ravel and Ravel JSON checkouts. The base client remains
independent. Like rust-postgres's serde_json integration, `Json<T>` accepts
both PostgreSQL JSON and version 1 JSONB in binary results.

```rust
let value = Json(Item { id: 42, ok: true });
let mut params = Params::new();
if let Err(e) = params.push(&value) { return Err(e); }
if let Err(e) = value.to_sql_as(JSON, &mut params) { return Err(e); }
```

Use explicit Result handling as in [the compiled test](tests/json.rt).
Rokio Postgres chooses parameter types before binding. The first parameter
defaults to JSONB (3802), the second explicitly selects JSON (114).
Read with `row.try_get::<Json<Item>>(0)`. An outer Option represents SQL
NULL. An Option inside Json represents a JSON null.

The shared parameter arena holds 2048 bytes including four length bytes
per parameter and the JSONB version byte where applicable. Decoding uses
a 256-node document with 4096 payload bytes, subject to the row limit.
JsonVersion retains the unexpected version and JsonData reports an offset
within the JSON text, excluding the version byte. The adapter maps syntax
and schema errors to the same JsonData variant.

Build the additional manifest and run without input for offline checks,
or supply a temporary trusted loopback PostgreSQL port on stdin to also
exercise prepared parameter binding, typed reads, NULLs and error recovery.

### Connection and TCP options

Both keyword strings and URLs accept `connect_timeout`, `tcp_user_timeout`,
`keepalives`, `keepalives_idle`, `keepalives_interval` and
`keepalives_retries`. For example, `connect_timeout=3 tcp_user_timeout=1500
keepalives_idle=30 keepalives_interval=5 keepalives_retries=4` sets a
three-second connection deadline and a 1500 ms TCP user timeout.
Other durations use seconds. Nonpositive duration values in strings leave
previous settings intact. Zero disables keepalives, any positive integer
enables them. Retries are an unsigned count.

The corresponding Config setters take Rokio Duration, bool or u32.
The get_ methods return copies. Durations saturate at Rokio's maximum
nanosecond count. The connection deadline applies only to socket setup
and returns `Error::Io(-110)` on expiry. TCP streams enable NODELAY and
default to keepalives with a two-hour idle period. Explicit Linux socket
settings outside kernel limits return IO errors during connection.
Unix sockets ignore TCP options. Cancellation sockets share the settings.
See [parser cases](tests/wire.rt) and [transport checks](tests/portal.rt).

### Session selection

`Config::target_session_attrs` and `get_target_session_attrs` use
`config::TargetSessionAttrs`. Both connection strings and URLs accept
`target_session_attrs=any` (default), `read-only` and `read-write`.
The latter two run `SHOW transaction_read_only` after startup and return
`Error::SessionMismatch` if the server setting differs. This checks the
session mode, including startup options. The client leaves that setting unchanged
and tries the next configured endpoint after a mismatch.

### Local failover and load balancing

Use up to eight trusted local endpoints in a connection string. Examples
include `host=/run/postgresql,127.0.0.1 port=5432,5433` and
`postgresql://postgres@[::1]:5433,localhost:5432/postgres`. In keyword
form one port applies to every host. Otherwise the counts must match.
An empty entry in a comma-separated port list selects 5432. Each keyword
value, including a list, is limited to 63 bytes.

Use `host=db1,db2 hostaddr=::1,127.0.0.1 port=5432,5433` to pair host
labels with numeric loopback addresses. A supplied address takes priority
over the host and bypasses name resolution. Both lists must have equal
length when supplied together. `Config::hostaddr` appends one
`rokio::net::IpAddr`. `get_hosts()` and `get_hostaddrs()` return each
explicit list and its active length.

The default `load_balance_hosts=disable` preserves input order.
`load_balance_hosts=random` or
`config.load_balance_hosts(config::LoadBalanceHosts::Random)` shuffles
the endpoints once per connection, keeping each address and port together.
Include the Rokio bootstrap `os` crate as a direct dependency of
`rokio_postgres` for Linux random bytes, as shown in both manifests.

The client tries startup and session selection in the chosen order and returns the
last error if all attempts fail. Cancellation and statement ownership use
the selected endpoint. `host_count()` and `get_ports()` expose the effective
host count and the array of ports with its active length. Single-endpoint
getters describe the first entry. For compatibility the `host` and
`host_path` setters replace the list, and `port` sets a common port.
Repeated host or port keys remain invalid.

### Trusted network connections

For an isolated test network, opt in with `Config::new_network()` or
`Config::from_network_str`. The regular constructors retain their local
restrictions. Network mode sends plaintext startup parameters, SQL and
results, and does not verify the server's identity. Use only with a
trusted peer and an isolated network. The optional [SCRAM provider](openssl/README.md)
verifies the server proof but leaves the transport unencrypted.
Use [the TLS entry point](openssl/README.md) for verified encryption.
Plain connection methods return `Error::TlsRequired` when the configuration
requires TLS or specifies direct TLS negotiation.

```rattle
let config = Config::from_network_str(
    b"host=pg-primary,pg-secondary port=5432 user=postgres dbname=postgres",
);
```

Call `connect().await` on the resulting config. Each TCP host can be a
numeric IPv4 or IPv6 address or a name accepted by Rokio. A matching
`hostaddr` skips DNS. Rokio uses its hosts file and DNS resolver, with up
to 16 addresses per name. The client tries the resolved addresses before
advancing to the next host. Random load balancing shuffles both lists.
Each socket gets its own connect timeout. A cancellation token retains
the selected address and port.

For a DNS name, `endpoint()` reports an unspecified IP and the configured
port. Use `resolve_host(index).await` and iterate with `next()` to inspect
TCP candidates. Out-of-range indices and Unix sockets return
`InvalidConfig(index)`.

The optional [network test](tests/portal.rt) runs with input `n5432`.
On an isolated network, provide a disposable trusted PostgreSQL server
on port 5432 with DNS alias `pgsrv`. In the client hosts file, map
`pgpair` to 127.0.0.1 first and the server IPv4 address second. Leave
the client's loopback port 5432 and server port 1 closed. The test checks
name resolution, fallback, cancellation and reuse after cancellation.

### Raw JSON

The optional JSON adapter also provides `RawJson<N>`, wrapping
`ravel_json::OwnedRawValue<N>`. It is the bounded equivalent of
`Json<Box<RawValue>>`. Use `to_sql_as(JSON, &mut params)` for original
JSON text. `Params::push` defaults to JSONB, which PostgreSQL normalizes.
The adapter validates returned text with the same document limits as
typed JSON. N limits the stored fragment after trimming outer whitespace.
The [live tests](tests/json.rt) cover version errors, insufficient
capacity, SQL NULL, JSON null and normalization.

The [JSONB integration test](tests/json.rt) sends a tagged enum wrapping
a record, reads the tag using PostgreSQL's `->>` operator and decodes
the result back into the enum. A missing required field yields `JsonData`.

PostgreSQL `"char"` maps to signed `i8`, including nullable values and
one-dimensional arrays. For nullable elements use `nullable_char_array`.
SQL `char(n)` maps to `Text<N>` and retains trailing spaces. Text also
decodes `name`, `varchar` and their arrays. Prepared statements accept
text scalar parameters for these types. Prepared statements and portals accept
typed text arrays for VARCHAR[], BPCHAR[] and NAME[]. They write the
expected member OID into the outgoing packet and leave the original
parameters reusable. Raw binary arrays still require exact OIDs. `Row::try_get` checks `FromSql::accepts` before
decoding NULL, so a mismatched optional type returns `WrongType`. Custom
decoders default to accepting any OID unless they override this method.

### Asynchronous messages

Call `client.set_notices(true)` before issuing a query to retain server
notices. `next_message().await` and `try_message()` return
`AsyncMessage::Notice(DbError)` and `AsyncMessage::Notification(Notification)`
in wire order. These calls run directly on the client in place of a
separate Rust connection task. The nonblocking method only inspects
buffered messages and returns `NoNotification` if there are none.
Notification-only reads leave queued notices in order. Notices never
replace the query's error diagnostic.

Use `client.connection().await` to borrow the idle session for manual
polling. This rolls back an abandoned transaction first.
`connection.poll_message(cx)` returns
`Poll<Option<Result<AsyncMessage, Error>>>`. It drains queued messages
before reading the socket, applies parameter updates and parks on read
readiness. `connection.next_message().await` drives the same poller.
Polling captures new idle notices even when query notice collection is
off. Previously discarded notices cannot be recovered.

The connection borrows the client exclusively. Drop it before submitting
a query. Dropping a pending message future or the connection view leaves
partial frames on the client. Socket EOF returns `Some(Err(Eof(n)))`
with the partial frame length. Errors are terminal and a subsequent poll
returns `None`. There is no independent connection task or concurrent
query submission through this view.

Query notice collection defaults to off. When enabled, notices share the
4096-byte queue with notifications. Drain both regularly. Overflow is
a terminal capacity error. Disabling collection leaves existing messages
available. See [the notice and fragmented-read tests](tests/notify.rt).

### INET, CIDR and UUID

Use `types::IpAddr::V4([u8; 4])` and `V6([u8; 16])` in network order.
As in postgres-types, plain IpAddr writes a full host mask and discards
the INET prefix on read. To retain the prefix, use one of these adapters.

* `types::IpInet::new(addr, prefix)` accepts INET hosts. Read back
  `address()` and `network_length()`.
* `types::IpCidr::new(addr, prefix)` accepts CIDR networks. It returns
  `Error::HostBitsSet` when any bit outside the prefix is set. Read back
  `first_address()` and `network_length()`.

Both return `Error::InvalidPrefix(prefix)` above 32 bits for IPv4 or 128
for IPv6. INET and CIDR use distinct OIDs. Cast explicitly in SQL to
convert between them. UUID uses `types::Uuid::from_bytes` and `as_bytes`
with 16 bytes in wire order.

All four types support `Params::push`, `Row::try_get`, nullable scalars
and fixed-length arrays. IPv4 and IPv6 can share an array. For nullable
elements bind an array of options and read with `nullable_inet_array`
(IpAddr), `nullable_ip_inet_array` (IpInet), `nullable_cidr_array` or
`nullable_uuid_array`. These adapters use binary values only.

### Geometry, MAC addresses and bit strings

Use the following values from `types` with `Params::push` and
`Row::try_get`. They also work with typed nulls and fixed-length arrays.

| PostgreSQL | Rattle constructor | Read nullable array elements with |
| --- | --- | --- |
| POINT | `Point::new(x, y)` using f64 coordinates | `nullable_point_array` |
| BOX | `Rect::new(a, b)` using opposite corners | `nullable_box_array` |
| PATH | `LineString::new(&points)` | `nullable_path_array` |
| MACADDR | `MacAddress::new([0, 1, 2, 3, 4, 5])` | `nullable_macaddr_array` |
| BIT, VARBIT | `BitVec::from_bytes(&bytes, bit_count)` | `nullable_bit_array` |

Rectangles normalize each axis separately. Paths store up to 127 points.
As in the Rust geo-types adapter, reading a closed path retains the
vertices and discards the closed flag. Writes always produce open paths.

Bit strings hold at most 16,320 bits, most significant bit first.
`get(index)` returns an optional bit. `to_bytes(&mut output)` zeroes
unused low bits in the final byte and returns the byte count. Parameters
default to VARBIT. Prepare a statement with a BIT target for fixed-width
values. The shared 2048-byte parameter budget includes length prefixes
and array headers, so multiple values can reach it before these limits.

### Timestamps

`types::SystemTime::from_unix_nanos(i128)` takes signed nanoseconds from
1970-01-01 UTC. `unix_nanos()` returns the stored instant. Construction
truncates fractions of a microsecond toward 2000-01-01 UTC, matching
[postgres-types](https://github.com/rust-postgres/rust-postgres/blob/master/postgres-types/src/lib.rs)
on the wire. Values outside the signed 64-bit microsecond range after
truncation return `Error::TimestampOutOfRange`. PostgreSQL interprets
the two extreme values as negative and positive infinity. The adapter
exposes their numeric values. The server validates the finite date range.

`Params::push` defaults to TIMESTAMPTZ. Use `params.timestamp(&value)`
for TIMESTAMP without time zone. Both share a binary representation,
so prepared statements accept either binding. `Row::try_get` reads both
into `SystemTime` or `core::Option<SystemTime>`. A timestamp without
time zone is interpreted as UTC. The adapter has no local time zone
or calendar API. See [the live timestamp checks](tests/advanced.rt).

For `[SystemTime; N]` and arrays of optional times, `push` defaults to
TIMESTAMPTZ[]. Use `params.timestamp_array(&values)` or
`params.nullable_timestamp_array(&values)` to specify TIMESTAMP[] in
an unprepared query. Prepared statements and portals accept either
typed binding for either timestamp array type. Read both with
`row.try_get::<[SystemTime; N]>(column)` or, for nullable elements,
`row.nullable_timestamp_array(column, &mut values)`. SQL NULL for the
entire column uses `core::Option<[SystemTime; N]>`. The same fixed-length
and packet limits apply as for numeric arrays.

### Binding SQL text and streaming portal pages

Like [tokio-postgres](https://docs.rs/tokio-postgres/latest/tokio_postgres/struct.Transaction.html#method.bind_raw),
`Transaction::bind` and `bind_raw` accept either a prepared statement or
SQL bytes. For example, inside an open transaction you can use

```rattle
let portal = match tx.bind_raw(b"SELECT generate_series($1::int4, $2::int4)", &[1i32, 3]).await {
    Ok(p) => p, Err(e) => return Err(e),
};
let first = match tx.query_portal(&portal, 2).await {
    Ok(rows) => rows, Err(e) => return Err(e),
};
```

Both methods accept `&Params` for mixed types. `bind_raw` also accepts a
borrowed fixed array of up to 16 values of one `ToSql` type, each encoding
exactly one parameter. Custom collections can implement
`portal::BindParams`. The encoded payload limit is 2048 bytes.
SQL text uses an extra Parse/Describe exchange on the unnamed statement
to infer parameter types. A later parse leaves already bound portals
intact. Invalid SQL can abort the transaction. Parameter count and type
mismatches detected after Describe leave the transaction usable.
Prepared statements skip that extra exchange.

Signed `i32` and unsigned `u32` page limits are supported. Zero or a
negative limit requests all remaining rows. The collected response
still has a 64-row bound. Use `query_portal_raw` for larger results.
After `next()` reaches `MaybeRow::None`, a suspended page has
`is_suspended() == true` and `rows_affected()` returns `Error::NotReady`
because PostgreSQL sent no command count. The existing consuming
`finish()` returns zero for a suspended page. Fetch the next page
sequentially with the same portal. The transaction borrows the client
exclusively and exposes a read-only `client()` view.

### Starting a session on a caller-supplied stream

```rattle
async fn session(port: u16) -> Result<rokio_postgres::Client, rokio_postgres::Error> {
    let socket = match rokio::net::TcpStream::connect_loopback(port).await {
        Ok(s) => s,
        Err(e) => return Err(rokio_postgres::Error::Io(e)),
    };
    let stream = rokio::io::BufStream::<_, 7, 256>::new(socket);
    let config = rokio_postgres::Config::new();
    config.connect_raw(stream).await
}
```

Like tokio-postgres with `NoTls`, `Config::connect_raw` sends startup
parameters over an existing stream. The caller must select and secure
the peer. Use only a trusted test transport. This entry point performs no TLS handshake.
Use `rokio_postgres_openssl::tls::connect_raw` to negotiate TLS on TCP.
The [SCRAM provider](openssl/README.md) also works with raw streams. The user, database, options and application
name are sent. Host, port, failover, target session checks, socket tuning
and connection timeouts do not apply. To bound startup, wrap the future
in `rokio::time::timeout`.

Rokio Postgres takes ownership of an `AsyncRead + AsyncWrite + Drop + 'static`
stream and returns one self-driven client. Use `client.connection().await`
for a borrowed message poller. A raw stream occupies a page-rounded mapping
with a maximum alignment of 4096. Dropping the client or canceling startup
releases the stream. Request writes handle partial progress and flush before
waiting for replies. Statements and portals belong to their original
session even when two streams report identical backend IDs and keys.

For a raw session, `cancel_query()` returns `Error::Io(-22)` because there
is no known endpoint to reconnect to. Use `cancel_query_raw` below.
The [transport tests](tests/raw.rt) cover one-byte duplex streams,
truncated and rejected startup, cancellation, faulty streams and a buffered
connection to a disposable PostgreSQL server.

### Cancellation on a caller-supplied transport

`CancelToken::cancel_query_raw(stream)` consumes a fresh trusted connection
to the same PostgreSQL server. It writes the private cancellation request,
flushes and shuts down the writer. The caller is responsible for selecting
and securing this connection. No TLS negotiation or peer check occurs
here. Never reuse the query connection or send the request to another
destination. Success means the request was sent. Check the interrupted
query's SQLSTATE for the outcome. Client and Transaction also expose
`cancel_query` and `cancel_query_raw`. Take a separate token before starting
a query when you need concurrent cancellation. See [portal tests](tests/portal.rt).
