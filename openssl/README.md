# SCRAM-SHA-256 with OpenSSL

The optional `rokio_postgres_openssl` adapter implements the PostgreSQL
SCRAM exchange using OpenSSL 3 libcrypto. It uses the existing async stream
and authenticates the server's final message before accepting startup.
It provides no TLS, host name verification or channel binding. SQL, results
and startup parameters travel in plaintext on a plain socket. Use a trusted
isolated network or a separately secured stream.

## Connecting

```rattle
use rokio_postgres::{Config, Client, Error};

async fn login<const N: usize>(password: &[u8; N]) -> Result<Client, Error> {
    let mut config = Config::new();
    if let Err(e) = config.password(password) { return Err(e); }
    rokio_postgres_openssl::enable(&mut config);
    config.connect().await
}
```

The password and provider must both be present. Setting just one fails
before connecting. Setting both requires SCRAM-SHA-256, even if the
server offers trust, cleartext, MD5 or only SCRAM-SHA-256-PLUS. The same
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
cc "$out/imports.o" -lcrypto -o "$out/image"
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
