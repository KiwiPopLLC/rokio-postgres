"""Exercise the compiled Rattle client against a fresh, disposable cluster."""
from pathlib import Path
import argparse
import os
import platform
import shutil
import socket
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def test(port):
    runner = []
    if platform.machine() != "x86_64":
        runner = [shutil.which("qemu-x86_64-static") or "qemu-x86_64", "-cpu", "max"]
    proc = subprocess.run([*runner, ROOT / "build/app"], input=port.to_bytes(2, "big"),
                          stdout=subprocess.PIPE, timeout=15)
    if proc.returncode != 0:
        raise SystemExit(f"client test failed at step {proc.returncode}, output {proc.stdout!r}")
    if port == 0:
        print("PASS packet bounds, binary separation, fragmented reads and malformed frames")
        return
    if proc.stdout != b"QTD":
        raise SystemExit(f"timer did not run while query awaited PostgreSQL: {proc.stdout!r}")
    print("PASS COPY IN and OUT, split rows, retry, abort, recovery and transaction rollback")
    print("PASS portal pagination, out-of-band cancellation (57014) and connection check")
    print("PASS prepared statement reuse, metadata, ownership and Close")
    print("PASS simple-query messages, typed queries and text overflow recovery")
    print("PASS transaction options, nested savepoints and failed-child recovery")
    print("PASS Config, typed values, NULL, cardinality, affected counts and overflow recovery")
    print("PASS commit, explicit and deferred rollback, aborted transaction recovery")
    print("PASS binary int4, SQLSTATE 22012, Sync and connection reuse")
    print("PASS concurrent timer and cancellation safety")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wire-only", action="store_true", help="Skip the local PostgreSQL test")
    args = parser.parse_args()
    test(0)
    if args.wire_only:
        return
    # Never use PGDATA, PGHOST or credentials from the invoking environment.
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    with tempfile.TemporaryDirectory(prefix="rokio-pg-") as tmp:
        db = Path(tmp) / "db"
        log = Path(tmp) / "postgres.log"
        subprocess.run(["initdb", "-D", db, "-U", "postgres", "-A", "trust",
                        "--no-sync", "--no-locale", "-E", "UTF8"], env=env,
                       stdout=subprocess.DEVNULL, check=True)
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        options = (f"-h 127.0.0.1 -p {port} -c unix_socket_directories='' "
                   "-c shared_buffers=16MB -c max_connections=8 -F")
        ctl = ["pg_ctl", "-D", db, "-w", "-t", "15"]
        try:
            subprocess.run([*ctl, "start", "-l", log, "-o", options], env=env, check=True)
            test(port)
        except BaseException:
            if log.exists():
                print(log.read_text())
            raise
        finally:
            if (db / "postmaster.pid").exists():
                subprocess.run([*ctl, "stop", "-m", "immediate"], env=env, check=True)


if __name__ == "__main__":
    main()
