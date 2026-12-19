# Compatibility with tokio-postgres

[Reference source](https://github.com/rust-postgres/rust-postgres/tree/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src) · [Upstream tests](https://github.com/rust-postgres/rust-postgres/tree/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/tests/test) · [Build and test](README.md#build-and-test)

## Database workflows

| Workflow | Rokio Postgres checks |
| --- | --- |
| Select an endpoint and connect a caller-provided stream | [Configuration](tests/advanced.rt), [wire protocol](tests/wire.rt), [raw streams](tests/raw.rt) |
| Bind parameters, stream rows and resume cursors | [Prepared statements](tests/prepared.rt), [streams](tests/streaming.rt), [portals](tests/portal.rt) |
| Recover from errors and coordinate transactions | [Pipelines](tests/pipeline.rt), [nested transactions](tests/nested.rt) |
| Exchange bulk data, JSON and asynchronous messages | [Binary COPY](tests/binary_copy.rt), [JSON](tests/json.rt), [notifications](tests/notify.rt) |

The [built-in catalog](src/catalog.rt) covers all 189 entries from the
[pinned postgres-types source](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/postgres-types/src/type_gen.rs).
The [wire tests](tests/wire.rt) check lookup, unknown OIDs and nested
array and range types. [Live tests](tests/prepared.rt) distinguish built-in
columns from a temporary composite type. The [custom type tests](tests/metadata.rt)
follow the [upstream lookup order](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src/prepare.rs).
Both clients resolved a domain over an enum inside an array, composite
fields after dropping an attribute, and a user-defined range on PostgreSQL
17. Both retained the old enum order across refresh and rollback.

Rokio uses explicit `describe_types` and `resolve_type` snapshots in place
of implicit cached lookups during prepare. Nested descriptors link by OID.
Each snapshot holds 32 custom types and 64 members shared by enums and
composites. Custom multiranges follow the pinned client's simple-type
fallback. There is no fallback query for servers without pg_range.

[Extended binary types](tests/extended.rt) cover the upstream
[geo-types, eui48 and bit-vec cases](https://github.com/rust-postgres/rust-postgres/tree/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/tests/test/types).
The adapters use local bounded values. Paths fit 127 vertices and bit
strings fit 16,320 bits. The tests exercise nullable arrays, prepared
bindings, malformed wire data and PostgreSQL 17 round trips.

The [network value tests](tests/advanced.rt) exercise the
[postgres-types cidr adapter](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/postgres-types/src/cidr_03.rs)
semantics for INET hosts and CIDR networks. Compared 41,472 address and
prefix pairs against Rust cidr 0.3.2, including each single set bit, both
zero addresses and all 256 prefix bytes. Both clients round-tripped
non-byte-aligned prefixes and mixed-family nullable arrays on PostgreSQL 17.
[Malformed binary fields](tests/extended.rt) exercise the decoder separately.

Use a disposable local PostgreSQL cluster for live tests. The JSON adapter
uses Ravel JSON. The Raxum notification integration also exercises
LISTEN/NOTIFY over a live connection.

The [network tests](tests/portal.rt) follow the upstream
[connection loop](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src/connect.rs).
Both clients reached PostgreSQL 17 across an isolated network in six
cases covering DNS, two addresses for one name, port fallback, numeric
override, numeric addressing and failed lookup followed by a valid host.
Each case also canceled a sleeping query, checked SQLSTATE 57014 and
reused the session.

## Password authentication

The [optional OpenSSL adapter](openssl/README.md) uses the
[upstream SCRAM exchange fixture](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/postgres-protocol/src/authentication/sasl.rs#L481).
The client message and server verifier matched. Tests rejected an
altered verifier, invalid salts, nonce mismatches, unsupported mechanisms
and iteration counts outside the configured range. [Raw stream tests](tests/raw.rt)
also check out-of-order authentication requests with one-byte buffers.

Both clients parsed passwords from URI and keyword options. Against
PostgreSQL 17 with SCRAM required, both returned SQLSTATE `28P01` for
an incorrect password and then logged in and read the integer 42 using
a bound parameter. The default builds still require no foreign libraries.

## TLS and channel binding

Compared [PostgreSQL TLS negotiation](openssl/tls.rt) against
[postgres-openssl](https://github.com/rust-postgres/rust-postgres/tree/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/postgres-openssl)
and tokio-postgres. Both clients ran 24 parameterized queries on
PostgreSQL 17 with channel binding required. Each query checked
`pg_stat_ssl`. Standard negotiation worked with DNS and IP identities.
Direct negotiation required PostgreSQL ALPN. Both clients rejected a
server without TLS, an untrusted root, a mismatched IP and a mismatched
DNS name in each negotiation mode.

## Automatic pipelining

The [driver tests](tests/driver.rt) exercise the
[upstream pipelining example](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src/lib.rs#L45-L93)
and the [connection polling model](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src/connection.rs).
Both clients prepared two statements alongside a syntax error, bound
and executed both, and returned 22 and 42. On PostgreSQL 17 both clients
processed a write, division by zero and two reads in first-poll order.
A timed-out batch still inserted its row before the next query.

The in-memory peer waits for two complete requests before releasing any
response. It sends the second reply while the third request is still
being written through a one-byte buffer. A disconnected peer wakes all
three callers. Live Rattle tests also check 24 simultaneous requests,
explicit statement cleanup, ordered notices and notifications, and
termination after the last handle drops.

The [scalar and typed client methods](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src/client.rs)
and [shared driver tests](tests/driver.rt) agreed on PostgreSQL 17 for
prepared and concurrent scalar reads, empty multi-column results, NULL
and wrong-type errors, and typed writes followed by reads. The single
and optional forms report row count errors before column count errors.
[Exclusive client](tests/streaming.rt) and [transaction](tests/portal.rt)
tests cover the same error ordering and subsequent reuse.

[Shared row streams](tests/driver.rt) follow the
[upstream query implementation](https://github.com/rust-postgres/rust-postgres/blob/fba8a4ba40e3bda6cdee5b821c7ebc4e4e5e5d33/tokio-postgres/src/query.rs).
Both clients streamed 1,025 prepared rows alongside another request,
finished a typed stream with the same count, returned zero for an empty
result and rejected invalid SQL before opening. Both delivered three
rows before SQLSTATE 22012 and recovered after abandoning a 4,096-row
stream. A separate one-byte Rattle peer interrupted a read inside a row
and verified that resuming yielded that row once.

[Execution counts](tests/streaming.rt) match tokio-postgres for a
200-row prepared query and a 100-row typed query inside a transaction.
A [shared session](tests/driver.rt) inserted and updated 513 rows with
`RETURNING` in each statement. Both clients reported SQLSTATE 22012 for
a failed delete and counted all 513 rows on retry.

## Remaining differences

* `query_scalar` returns bounded `ScalarRows`. Type conversion runs when
  calling `get`, so a bad conversion can surface later than in Rust's
  eagerly decoded vector. Single and optional scalar calls decode eagerly.

* TCP beyond loopback and DNS require explicit network mode. Rokio's
  bounded resolver differs from the system resolver. Password
  authentication requires the SCRAM adapter, printable ASCII and 4,096
  to 100,000 iterations. MD5 and cleartext passwords are unsupported.
  TLS uses a separate connector and an owned TCP stream. It has no
  automatic host selection, client certificate or plaintext fallback. `connect_raw` accepts an existing stream
  and requires a separate caller-supplied stream for raw cancellation.
* Automatic pipelining uses the opt-in `driver` module. It supports
  collected queries, extended row streams and prepares with 16 exchanges
  in flight. A stream buffers eight rows and returns slots in groups of
  four. Backpressure can start at different points from Rust. The default
  exclusive client still handles simple-query streams, transaction guards,
  portals and COPY. Prepared statements require explicit cleanup. Abandoning a
  prepare can leave the statement on the server until disconnect.
* Binary codec coverage is finite. Arrays are one-dimensional. A streamed row
  has room for 16 columns and 4096 bytes. Collected extended results also
  have a 64-row limit. Use streaming for larger result sets and check the
  README for the independent message and parameter limits.

## Reproducing the checks

Follow the README for the manifests and any fixtures. The linked Rattle tests
exercise this port. The Rust links identify the reference behavior. The
self-hosted compiler's `--unproved` mode compiles these tests without
verifying source contracts. Run the resulting programs to check behavior.
