"""python3 -m faucet check   looks at the settings and the chain, changes nothing
python3 -m faucet serve   runs the faucet for this computer only"""

import argparse
import logging
import sys
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from .config import load
from .start import build
from .web import create_app


class Server(ThreadingMixIn, WSGIServer):
    """Threaded WSGI server with daemon threads."""

    daemon_threads = True


def main():
    """Run the faucet: check settings or serve the WSGI app."""
    parser = argparse.ArgumentParser(
        prog="faucet",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=["check", "serve"])
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--port", type=int, default=8098)
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        config = load(options.config)
    except (OSError, ValueError, TypeError) as error:
        sys.exit(f"{options.config}: {error}")

    faucet = build(config)
    if options.command == "check":
        facts, problems = faucet.check()
        for label, value in {
            "mode": config.mode,
            **facts,
            "so far": faucet.store.summary() or "no accounts",
        }.items():
            print(f"{label:<10}{value}")
        print("\n".join(f"PROBLEM   {problem}" for problem in problems) or "ready")
        sys.exit(bool(problems))
    with make_server("127.0.0.1", options.port, create_app(faucet), Server) as server:
        print(
            f"{config.mode} faucet on http://127.0.0.1:{options.port}  (Ctrl+C stops it)"
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
