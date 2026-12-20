# Reporting a security concern

Use Rokio Postgres with trusted inputs and disposable local data. Only the latest
preview is evaluated for fixes. There is no support or response-time guarantee.

The default connection is unencrypted. OpenSSL, authentication, protocol traces and peer behavior remain outside the proof.

If GitHub offers **Report a vulnerability** in the repository's Security
tab, use it to send a private report. Otherwise open a blank issue titled
“Private security contact requested” and ask a maintainer for a confidential
channel. Keep the affected feature, reproducer, logs and impact out of the
public issue. Wait for a private channel before sharing details.

In private, include the tag or commit, compiler revision, platform, observed
impact and the smallest synthetic reproducer you can share. Remove passwords,
keys, connection strings, tokens and personal data. Coordinate disclosure
with the maintainers while they investigate and prepare a fix.
