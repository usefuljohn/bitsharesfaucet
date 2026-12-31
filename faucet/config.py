"""Reads config.toml. A misspelt or missing setting stops the faucet instead of being guessed."""

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from .chain import MAINNET


@dataclass(frozen=True)
class Config:
    """Faucet settings loaded from config.toml. Invalid values stop the faucet."""

    registrar: str
    nodes: list
    mode: str = "preview"
    chain_id: str = MAINNET
    referrer: str = ""
    referrer_percent: float = 0
    key_file: str = ""
    database: str = "faucet.db"
    max_fee: float = 10
    accounts_in_total: int = 1
    accounts_per_day: int = 25
    accounts_per_network_per_day: int = 2
    accounts_per_network_per_hour: int = 5
    offers_per_network_per_hour: int = 10
    offer_minutes: int = 30
    # Raw API request rate limits: count every /api hit per network, not just
    # registrations. Stops scanners and bots at the door before any business
    # logic runs. A human makes a handful of requests; a bot makes thousands.
    requests_per_network_per_hour: int = 60
    requests_per_network_per_day: int = 300
    # Failure-based blocking: if a network keeps getting refusals (bad keys,
    # forged offers, bad proof of work), block it for the rest of the hour.
    # A typoed key once or twice is fine; hammering malformed requests is not.
    max_refusals_per_hour: int = 10
    wallet_origins: tuple = ()
    trusted_proxies: tuple = ()
    naming_scheme: str = "random"
    # Proof of Work: 0 = disabled, >0 = enabled with difficulty
    pow_cpu: int = 0  # CPU PoW: leading zero bits required (e.g., 20)
    pow_ram_kib: int = 0  # RAM PoW: memory in KiB (e.g., 1024 = 1 MiB)
    pow_ram_iterations: int = 1  # RAM PoW: passes over memory

    # Additional spam defenses (all optional, 0/disabled by default)
    honeypot_fields: (
        tuple
    ) = ()  # field names that if present = bot (e.g., ("website", "url"))
    min_offer_age_seconds: int = 0  # minimum seconds between offer and registration
    fingerprint_enabled: bool = False  # enable browser fingerprinting
    fingerprint_fields: tuple = ()  # headers to include in fingerprint
    fingerprint_per_hour: int = 0  # max registrations per fingerprint per hour
    fingerprint_per_day: int = 0  # max registrations per fingerprint per day

    def __post_init__(self):
        for field in fields(self):
            value, kind = getattr(self, field.name), field.type
            if kind is bool:
                wanted = bool
            elif kind is float:
                wanted = (int, float)
            elif kind in (list, tuple):
                wanted = (list, tuple)
            else:
                wanted = kind
            if not isinstance(value, wanted):
                raise TypeError(f"{field.name} has the wrong kind of value")
            if kind in (int, float) and value < 0:
                raise ValueError(f"{field.name} cannot be negative")
        if self.mode not in ("preview", "live"):
            raise ValueError('mode must be "preview" or "live"')
        if self.mode == "live" and not self.key_file:
            raise ValueError("live mode needs key_file")
        if self.referrer_percent > 100:
            raise ValueError("referrer_percent cannot be over 100")
        if not self.nodes:
            raise ValueError("set at least one node")
        if self.naming_scheme not in ("random", "wordlist"):
            raise ValueError('naming_scheme must be "random" or "wordlist"')
        if self.pow_cpu < 0:
            raise ValueError("pow_cpu cannot be negative")
        if self.pow_cpu > 32:
            raise ValueError("pow_cpu cannot exceed 32 (max leading zero bits)")
        if self.pow_ram_kib < 0:
            raise ValueError("pow_ram_kib cannot be negative")
        if self.pow_ram_kib > 1048576:  # 1 GiB max
            raise ValueError("pow_ram_kib cannot exceed 1048576 (1 GiB)")
        if self.pow_ram_iterations < 1:
            raise ValueError("pow_ram_iterations must be at least 1")
        if self.pow_ram_iterations > 100:
            raise ValueError("pow_ram_iterations cannot exceed 100")
        if self.min_offer_age_seconds < 0:
            raise ValueError("min_offer_age_seconds cannot be negative")
        if self.min_offer_age_seconds > 86400:
            raise ValueError("min_offer_age_seconds cannot exceed 86400 (1 day)")
        if self.fingerprint_per_hour < 0:
            raise ValueError("fingerprint_per_hour cannot be negative")
        if self.fingerprint_per_day < 0:
            raise ValueError("fingerprint_per_day cannot be negative")
        if self.fingerprint_enabled and not self.fingerprint_fields:
            raise ValueError(
                "fingerprint_fields must not be empty when fingerprint_enabled is True"
            )


def load(path):
    """Load and validate config.toml, returning a Config."""
    path = Path(path)
    settings = tomllib.loads(path.read_text("utf8"))
    unknown = set(settings) - {field.name for field in fields(Config)}
    if unknown:
        raise ValueError("unknown settings: " + ", ".join(sorted(unknown)))
    for name in (
        "database",
        "key_file",
    ):  # relative to the settings file, wherever we are started from
        if settings.get(name):
            settings[name] = str(path.parent / Path(settings[name]).expanduser())
    settings.setdefault("database", str(path.parent / "faucet.db"))
    return Config(**settings)
