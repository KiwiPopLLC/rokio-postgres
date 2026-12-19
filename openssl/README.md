# Verified TLS and SCRAM with OpenSSL

The optional `rokio_postgres_openssl` adapter works with Rokio's
[OpenSSL 3 client](https://github.com/KiwiPopLLC/rokio/tree/feat/rust-library-parity/openssl).
It verifies the peer certificate before sending startup parameters.
Keep both repositories on revisions with the TLS adapter.

## Connecting

Supply a connected Rokio TCP socket and its expected service identity.
For a private CA replace `SslConnector::new()` with
`SslConnector::with_ca_file(b"ca.pem")`.

```rattle
use rokio::net::TcpStream;
use rokio_postgres::{Config, Client, config::{SslMode, ChannelBinding}};
use rokio_postgres_openssl::tls::{self, SslConnector};

async fn login<const N: usize>(tcp: TcpStream, password: &[u8; N]) -> Result<Client, tls::Error> {
    let mut config = Config::new();
    config.ssl_mode(SslMode::Require);
    config.channel_binding(ChannelBinding::Require);
    if let Err(e) = config.password(password) { return Err(tls::Error::Postgres(e)); }
    rokio_postgres_openssl::enable(&mut config);
    let connector = match SslConnector::new() {
        Ok(v) => v, Err(e) => return Err(tls::Error::Tls(e)),
    };
    tls::connect_raw(&config, tcp, b"db.example.test", &connector).await
}
```

`tls::connect_raw` sends PostgreSQL's SSLRequest and requires an affirmative
reply. For PostgreSQL 17 or later use `sslmode=require sslnegotiation=direct`
to start TLS immediately and require the `postgresql` ALPN protocol.
The raw API leaves address selection, retries and deadlines to the caller.
Use `tls::connect_tls` for a fresh SSLRequest stream when invoking
`CancelToken::cancel_query_raw`.

| Setting | Behavior |
| --- | --- |
| `sslmode=prefer` (default) | The explicit TLS adapter requires encryption. Plain `Config::connect` uses no TLS. Direct negotiation requires `require`. |
| `sslmode=require` | Plain entry points return `Error::TlsRequired`. Use the TLS adapter. |
| `sslmode=disable` | The TLS adapter rejects the configuration. |
| `channel_binding=prefer` (default) | Select SCRAM-SHA-256-PLUS when a verified certificate digest and the mechanism are available. |
| `channel_binding=require` | Fail if the server or stream cannot support binding. |
| `channel_binding=disable` | Use SCRAM-SHA-256 without binding. |

Binding uses the verified certificate's RFC 5929 `tls-server-end-point`
digest. For another TLS implementation, `Config::connect_raw_with_binding`
requires the caller to authenticate the stream and supply its actual
digest. Pass length zero only if binding is unavailable. Never derive
this input from a peer-supplied string.

## Passwords

For a trusted isolated plaintext connection, configure the provider
with `enable` and call `config.connect().await`. Startup, SQL and results
are visible on a plaintext transport. SCRAM authenticates the exchange
without encrypting subsequent traffic.

The password and provider must both be present. Setting just one fails
before database startup. Setting both requires a supported SCRAM exchange.
The client rejects trust, cleartext and MD5 authentication. The same
rules apply to `Config::connect_raw`. Failures use `Error::Authentication`
with an `auth::Failure` reason. A server ErrorResponse keeps its SQLSTATE,
including `28P01` for a rejected password.

`password` copies 1 through 256 bytes. Connection strings support a
`password` keyword, URI user info and URI query parameters up to 63
decoded bytes. The provider accepts printable ASCII. It rejects other
passwords because SASLprep is unavailable. `get_password()` returns
the borrowed buffer and used length. Treat the entire configuration
and connection string as sensitive. No secure erasure is guaranteed
for configuration storage or copies.

The server nonce must extend the client's 24 characters and fit 256
characters in total. The decoded salt must fit 96 bytes. The provider
accepts the standard three server-first attributes, in order, and
4,096 through 100,000 iterations. PBKDF2 runs synchronously on the
polling thread. The upper bound limits latency but a timeout cannot
interrupt a running OpenSSL call. A canceled startup drops the stream.
No provider state is shared across connection attempts.

## Building and testing

Use the self-hosted Rattle compiler, a C linker driver and OpenSSL 3
development files. Run this Bash block from the repository root.
The [manifest](manifest) lists dependencies in build order. To use
this adapter in an application, replace its final line with your
application root and dependencies. Keep the crate name `app`.

```bash
set -e
out="$(mktemp -d)"
objects=()
while read -r name root deps; do
    args=(--library-crates core,os --crate-name "$name")
    for dep in $deps; do
        args+=(--interface "$out/$dep.rti" --codegen-interface "$out/$dep.rtc")
    done
    rattle interface "${args[@]}" --output "$out/$name.rti" --codegen-output "$out/$name.rtc" "$root"
    rattle bodies "${args[@]}" --output "$out/$name.b" "$root"
    objects=("$out/$name.b" "${objects[@]}")
done < openssl/manifest
rattle object --crate-name app -O3 --whole-program --output "$out/app.o" "${objects[@]}"
rattle imports --crate-name app --output "$out/imports.o" "$out/app.o"
cc "$out/imports.o" -lssl -lcrypto -o "$out/image"
rattle link --unproved --crate-name app --output "$out/auth" --image "$out/image" "$out/app.o"
"$out/auth" </dev/null
```

Empty input runs the [protocol fixture and failure checks](tests.rt).
The build does not verify contracts or the foreign implementation.
For the optional live checks, use a disposable PostgreSQL cluster on
IPv4 loopback with SCRAM required, the database and role `postgres`
and the fixture password `synthetic-test-only`. Supply its decimal
port followed by a newline to `"$out/auth"`. The test checks that
an incorrect fixture password produces `28P01`, logs in with the
correct one and runs a bound integer query. Never use the fixture
password on a real database.

For TLS checks, prefix the port with `t`. Use the disposable setup above
with TLS enabled, a private root in `ca.pem` in the test working directory
and a server certificate with subject alternative names `db.example.test`
and `127.0.0.1`. Keep the root outside the system trust store. The tests
check certificate failures, both negotiation modes and encrypted queries
with SCRAM channel binding required. Prefix a non-TLS server's port with
`n` to check refusal without plaintext fallback.
