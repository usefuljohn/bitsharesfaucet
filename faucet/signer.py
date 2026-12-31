"""Signs with the registrar's active key. Only loaded in live mode; needs the coincurve package."""

import hashlib
import os
import stat

from .chain import b58decode, public_key_text


def _sha256(data):
    return hashlib.sha256(data).digest()


def _canonical(signature):
    """The chain refuses signatures whose two halves could be written a second way."""

    def tidy(half):
        return not half[0] & 0x80 and not (half[0] == 0 and not half[1] & 0x80)

    return tidy(signature[1:33]) and tidy(signature[33:65])


class Signer:
    """Signs transactions with the registrar's active key. Live mode only."""

    def __init__(self, key_file):
        try:
            import coincurve
        except ImportError:
            raise SystemExit(
                "Live mode needs the coincurve package, which is not installed."
            ) from None
        if os.stat(key_file).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise SystemExit(
                f"Other users can read {key_file}. Run: chmod 600 {key_file}"
            )
        with open(key_file, encoding="ascii") as file:
            raw = b58decode(file.read().strip())
        if (
            len(raw) != 37
            or raw[0] != 0x80
            or _sha256(_sha256(raw[:33]))[:4] != raw[33:]
        ):
            raise SystemExit(
                "key_file does not hold a private key in the usual format (starting with 5)."
            )
        self._key = coincurve.PrivateKey(raw[1:33])
        self.public_key = public_key_text(self._key.public_key.format())

    def sign(self, chain_id, data):
        """A signature in the chain's format, or None if these bytes can't get a canonical one."""
        signature = self._key.sign_recoverable(
            _sha256(bytes.fromhex(chain_id) + data), hasher=None
        )
        compact = bytes([signature[64] + 31]) + signature[:64]
        return compact.hex() if _canonical(compact) else None
