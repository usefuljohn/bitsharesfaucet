"""The web address the wallet talks to, as a plain WSGI app."""

import ipaddress
import json
import logging

from . import __doc__ as about
from .chain import ChainError
from .service import Refused

log = logging.getLogger("faucet")
STATUS = {
    200: "OK",
    201: "Created",
    204: "No Content",
    400: "Bad Request",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Content Too Large",
    415: "Unsupported Media Type",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}
LARGEST_REQUEST = 8192


def visitor_address(environ, trusted_proxies):
    """The visitor's own address. X-Forwarded-For counts only when our own proxy added it."""
    trusted = [ipaddress.ip_network(entry) for entry in trusted_proxies]

    def ours(text):
        try:
            return any(ipaddress.ip_address(text) in network for network in trusted)
        except ValueError:
            return False

    address = environ.get("REMOTE_ADDR", "")
    hops = [
        hop.strip()
        for hop in environ.get("HTTP_X_FORWARDED_FOR", "").split(",")
        if hop.strip()
    ]
    while ours(address) and hops:
        address = (
            hops.pop()
        )  # from the right: anything further left can be made up by the visitor
    return address


def create_app(faucet):
    """Build the WSGI app that handles /api/v1/names and /api/v1/accounts."""
    config = faucet.config

    def read_account(environ):
        if (
            environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise Refused("Please send JSON.", 415)
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        if length > LARGEST_REQUEST:
            raise Refused("The request is too large.", 413)
        try:
            body = json.loads(environ["wsgi.input"].read(max(length, 0)))
        except (ValueError, RecursionError):
            raise Refused("The request is not valid JSON.") from None
        return body.get("account") if isinstance(body, dict) else None

    def extract_fingerprint(environ):
        """Extract configured fingerprint headers from request.

        Always returns a dict (possibly empty) so fingerprint rate limiting
        still applies when a client sends none of the configured headers.
        """
        fp = {}
        for field in config.fingerprint_fields:
            header_name = "HTTP_" + field.upper().replace("-", "_")
            value = environ.get(header_name, "")
            if value:
                fp[field] = value
        return fp

    def answer(environ, address):
        method, path = environ["REQUEST_METHOD"], environ.get("PATH_INFO", "").rstrip(
            "/"
        )
        if path == "" and method == "GET":
            return 200, {"about": about, "mode": config.mode}
        # Rate-limit raw API requests at the door: stops scanners and bots
        # before any business logic runs, while humans making a handful of
        # requests are unaffected.
        faucet.check_request_limits(address)
        if path not in ("/api/v1/names", "/api/v1/accounts"):
            raise Refused("There is nothing here.", 404)
        # Strict origin binding: every API request must come from a configured wallet origin.
        if environ.get("HTTP_ORIGIN") not in config.wallet_origins:
            raise Refused("This faucet only serves its configured wallets.", 403)
        if method == "OPTIONS":
            return 204, None
        if method != "POST":
            raise Refused("Please use POST.", 405)
        if path == "/api/v1/names":
            return 200, faucet.offer(address)

        account = read_account(environ)
        fingerprint = None
        if config.fingerprint_enabled:
            fingerprint = extract_fingerprint(environ)
        result = faucet.register(account, address, fingerprint)
        return (200 if "error" in result else 201), result

    def app(environ, start_response):
        address = visitor_address(environ, config.trusted_proxies)
        try:
            status, body = answer(environ, address)
        except Refused as refused:
            # Track refusals for failure-based blocking; a network that keeps
            # getting refusals is blocked for the rest of the hour.
            blocked = faucet.record_refusal(address)
            if blocked:
                status, body = 429, {
                    "error": {
                        "base": [
                            "Too many failed requests from your network. Please try again later."
                        ]
                    }
                }
            else:
                status, body = refused.status, {"error": {"base": [str(refused)]}}
        except ChainError as error:
            log.error("%s", error)
            status, body = 503, {
                "error": {
                    "base": [
                        "The BitShares network can't be reached. Please try again."
                    ]
                }
            }
        except Exception:  # pylint: disable=broad-exception-caught
            # A WSGI app must never let an exception propagate to the server.
            log.exception("unexpected")
            status, body = 500, {
                "error": {"base": ["Something went wrong. Please try again."]}
            }
        data = b"" if body is None else json.dumps(body).encode()
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(data))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Vary", "Origin"),
        ]
        origin = environ.get("HTTP_ORIGIN")
        if origin in config.wallet_origins:
            headers += [
                ("Access-Control-Allow-Origin", origin),
                ("Access-Control-Allow-Methods", "POST"),
                ("Access-Control-Allow-Headers", "Accept, Content-Type"),
            ]
        start_response(f"{status} {STATUS[status]}", headers)
        return [data]

    return app
