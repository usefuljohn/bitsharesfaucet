"""What the faucet remembers, in one SQLite file: registrations, counters and its own secret."""

import contextlib
import os
import secrets
import sqlite3
from dataclasses import dataclass

TABLES = """
CREATE TABLE IF NOT EXISTS secret (one INTEGER PRIMARY KEY CHECK (one = 1), value BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS registration (
    name TEXT PRIMARY KEY, pair TEXT NOT NULL UNIQUE, offer TEXT NOT NULL UNIQUE,
    client TEXT, day INTEGER NOT NULL, state TEXT NOT NULL, fee INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS offered (client TEXT NOT NULL, hour INTEGER NOT NULL, times INTEGER NOT NULL,
    PRIMARY KEY (client, hour));
CREATE TABLE IF NOT EXISTS registered (client TEXT NOT NULL, hour INTEGER NOT NULL, times INTEGER NOT NULL,
    PRIMARY KEY (client, hour));
CREATE TABLE IF NOT EXISTS registered_day (client TEXT NOT NULL, day INTEGER NOT NULL, times INTEGER NOT NULL,
    PRIMARY KEY (client, day));
CREATE TABLE IF NOT EXISTS requests (client TEXT NOT NULL, hour INTEGER NOT NULL, times INTEGER NOT NULL,
    PRIMARY KEY (client, hour));
CREATE TABLE IF NOT EXISTS requests_day (client TEXT NOT NULL, day INTEGER NOT NULL, times INTEGER NOT NULL,
    PRIMARY KEY (client, day));
CREATE TABLE IF NOT EXISTS refusals (client TEXT NOT NULL, hour INTEGER NOT NULL, times INTEGER NOT NULL,
    PRIMARY KEY (client, hour));
"""


class LimitReached(Exception):
    """Raised when a rate or total limit has been reached."""


@dataclass
class Limits:
    """Registration limits checked before any money is spent."""

    per_client: int  # max accounts per network per day
    per_day: int  # max accounts per calendar day
    in_total: int  # hard cap on total accounts ever created


class Store:
    """SQLite backend: registrations, counters and the faucet's own secret."""

    def __init__(self, path):
        self.path = str(path)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with self._open() as db:
            db.executescript(TABLES)
            db.execute(
                "INSERT OR IGNORE INTO secret VALUES (1, ?)", [secrets.token_bytes(32)]
            )
            [self.secret] = db.execute("SELECT value FROM secret").fetchone()

    @contextlib.contextmanager
    def _open(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def _alone(self):
        """One writer at a time, so two requests can't both take the last free place."""
        with self._open() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def count_offer(self, client, hour, limit):
        """Count an offer request for the client in this hour; raise if over limit."""
        with self._alone() as db:
            db.execute("DELETE FROM offered WHERE hour < ?", [hour - 1])
            db.execute(
                "INSERT INTO offered VALUES (?, ?, 1) "
                "ON CONFLICT DO UPDATE SET times = times + 1",
                [client, hour],
            )
            [times] = db.execute(
                "SELECT times FROM offered WHERE client = ? AND hour = ?",
                [client, hour],
            ).fetchone()
            if times > limit:
                raise LimitReached(
                    "Too many name requests from your network. Please try again in an hour."
                )

    def count_registration(self, client, hour, limit, error_message=None):
        """Count a registration for the client in this hour; raise if over limit."""
        with self._alone() as db:
            db.execute("DELETE FROM registered WHERE hour < ?", [hour - 1])
            db.execute(
                "INSERT INTO registered VALUES (?, ?, 1) "
                "ON CONFLICT DO UPDATE SET times = times + 1",
                [client, hour],
            )
            [times] = db.execute(
                "SELECT times FROM registered WHERE client = ? AND hour = ?",
                [client, hour],
            ).fetchone()
            if times > limit:
                raise LimitReached(
                    error_message
                    or "Your network has had its free accounts for this hour. "
                    "Please try again later.",
                )

    def count_registration_day(self, client, day, limit, error_message=None):
        """Count a registration for the client in this day; raise if over limit."""
        with self._alone() as db:
            db.execute("DELETE FROM registered_day WHERE day < ?", [day - 1])
            db.execute(
                "INSERT INTO registered_day VALUES (?, ?, 1) "
                "ON CONFLICT DO UPDATE SET times = times + 1",
                [client, day],
            )
            [times] = db.execute(
                "SELECT times FROM registered_day WHERE client = ? AND day = ?",
                [client, day],
            ).fetchone()
            if times > limit:
                raise LimitReached(
                    error_message
                    or "This fingerprint has had its free accounts for today. "
                    "Please try again tomorrow.",
                )

    def count_request(self, client, hour, limit, error_message=None):
        """Count a raw API request for the client in this hour; raise if over limit.

        Runs before any business logic, so scanners and bots are stopped at the
        door while humans making a handful of requests are unaffected.
        """
        with self._alone() as db:
            db.execute("DELETE FROM requests WHERE hour < ?", [hour - 1])
            db.execute(
                "INSERT INTO requests VALUES (?, ?, 1) "
                "ON CONFLICT DO UPDATE SET times = times + 1",
                [client, hour],
            )
            [times] = db.execute(
                "SELECT times FROM requests WHERE client = ? AND hour = ?",
                [client, hour],
            ).fetchone()
            if times > limit:
                raise LimitReached(
                    error_message
                    or "Too many requests from your network. Please try again later."
                )

    def count_request_day(self, client, day, limit, error_message=None):
        """Count a raw API request for the client in this day; raise if over limit."""
        with self._alone() as db:
            db.execute("DELETE FROM requests_day WHERE day < ?", [day - 1])
            db.execute(
                "INSERT INTO requests_day VALUES (?, ?, 1) "
                "ON CONFLICT DO UPDATE SET times = times + 1",
                [client, day],
            )
            [times] = db.execute(
                "SELECT times FROM requests_day WHERE client = ? AND day = ?",
                [client, day],
            ).fetchone()
            if times > limit:
                raise LimitReached(
                    error_message
                    or "Too many requests from your network today. Please try again tomorrow."
                )

    def count_refusal(self, client, hour, limit, error_message=None):
        """Count a refused request for the client in this hour; raise if over limit.

        Used for failure-based blocking: a network that keeps getting refusals
        (bad keys, forged offers, bad proof of work) is temporarily blocked.
        """
        with self._alone() as db:
            db.execute("DELETE FROM refusals WHERE hour < ?", [hour - 1])
            db.execute(
                "INSERT INTO refusals VALUES (?, ?, 1) "
                "ON CONFLICT DO UPDATE SET times = times + 1",
                [client, hour],
            )
            [times] = db.execute(
                "SELECT times FROM refusals WHERE client = ? AND hour = ?",
                [client, hour],
            ).fetchone()
            if times > limit:
                raise LimitReached(
                    error_message
                    or "Too many failed requests from your network. Please try again later."
                )

    def pair_used(self, pair):
        """Return True if this word pair is already used."""
        with self._open() as db:
            return (
                db.execute(
                    "SELECT 1 FROM registration WHERE pair = ?", [pair]
                ).fetchone()
                is not None
            )

    def reserve(self, name, pair, offer, client, day, limits):
        """Takes a place before any money is spent. Raises LimitReached if there is none."""
        with self._alone() as db:

            def count(where, *values):
                return db.execute(
                    f"SELECT COUNT(*) FROM registration WHERE {where}", values
                ).fetchone()[0]

            db.execute("UPDATE registration SET client = NULL WHERE day < ?", [day])
            if count("offer = ?", offer):
                raise LimitReached(
                    "This offer has already been used. Please ask for new names."
                )
            if count("pair = ?", pair):
                raise LimitReached(
                    "That name has just been taken. Please ask for new names."
                )
            if count("client = ? AND day = ?", client, day) >= limits.per_client:
                raise LimitReached(
                    "Your network has had its free accounts for today. Please try again tomorrow."
                )
            if count("day = ?", day) >= limits.per_day:
                raise LimitReached(
                    "Today's free accounts have all been given out. Please try again tomorrow."
                )
            if count("1") >= limits.in_total:
                raise LimitReached(
                    "This faucet has given out all of its free accounts."
                )
            db.execute(
                "INSERT INTO registration (name, pair, offer, client, day, state) "
                "VALUES (?, ?, ?, ?, ?, 'started')",
                [name, pair, offer, client, day],
            )

    def settle(self, name, state, fee):
        """Record the final state and fee for a registration."""
        with self._alone() as db:
            db.execute(
                "UPDATE registration SET state = ?, fee = ? WHERE name = ?",
                [state, fee, name],
            )

    def release(self, name):
        """Gives the place back. Only for a registration that certainly did not happen."""
        with self._alone() as db:
            db.execute("DELETE FROM registration WHERE name = ?", [name])

    def summary(self):
        """Summarize registrations by state: account counts and total fees."""
        with self._open() as db:
            return {
                state: {"accounts": count, "fees": fees}
                for state, count, fees in db.execute(
                    "SELECT state, COUNT(*), SUM(fee) FROM registration GROUP BY state"
                )
            }
