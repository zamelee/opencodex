"""Create a sanitized copy of the live database for an EXE preflight.

The production database contains DPAPI-protected credentials. A release
process may run under a different Windows security context than the desktop
app even when it belongs to the same user. Replace those values with empty
strings so the preflight can validate the real schema without depending on
DPAPI access.
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("destination")
    parser.add_argument("--gateway-port", type=int, required=True)
    parser.add_argument("--web-port", type=int, required=True)
    args = parser.parse_args()

    source = Path(args.source)
    destination = Path(args.destination)
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()

    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
        dst.execute(
            "UPDATE settings SET value=? WHERE key='listen_host'",
            ("127.0.0.1",),
        )
        dst.execute(
            "UPDATE settings SET value=? WHERE key='web_host'",
            ("127.0.0.1",),
        )
        dst.execute(
            "UPDATE settings SET value=? WHERE key='listen_port'",
            (str(args.gateway_port),),
        )
        dst.execute(
            "UPDATE settings SET value=? WHERE key='web_port'",
            (str(args.web_port),),
        )
        dst.execute("UPDATE upstreams SET api_key_enc=''")
        dst.execute("UPDATE client_keys SET key_enc=''")
        dst.commit()
    finally:
        dst.close()
        src.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
