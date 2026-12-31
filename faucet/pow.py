"""Proof of Work: CPU (hashcash) and RAM (memory-hard) challenges."""

import hashlib
import hmac
import os
import struct
import time
from dataclasses import dataclass

# ---- CPU PoW (hashcash-style) ----

CPU_VERSION = 1
CPU_PREFIX = b"pow:cpu:"  # 8 bytes


def cpu_challenge(secret: bytes, client_id: str, difficulty: int) -> bytes:
    """Generate a CPU PoW challenge for a client."""
    # Format: prefix(8) | version(1) | difficulty(1) | timestamp(8) | client_hash(16) | random(8)
    timestamp = int(time.time())
    client_hash = hmac.new(secret, client_id.encode(), hashlib.sha256).digest()[:16]
    random_bytes = os.urandom(8)
    core = (
        struct.pack(">BBQ", CPU_VERSION, difficulty, timestamp)
        + client_hash
        + random_bytes
    )
    return CPU_PREFIX + core


def cpu_verify(
    secret: bytes, client_id: str, challenge: bytes, solution: int, max_age: int = 3600
) -> bool:
    """Verify a CPU PoW solution."""
    if not challenge.startswith(CPU_PREFIX):
        return False
    prefix_len = len(CPU_PREFIX)
    core = challenge[prefix_len:]
    if (
        len(core) != 1 + 1 + 8 + 16 + 8
    ):  # version + difficulty + timestamp + client_hash + random
        return False

    version = core[0]
    difficulty = core[1]
    if version != CPU_VERSION:
        return False

    # Check timestamp not too old
    timestamp = struct.unpack(">Q", core[2:10])[0]
    if int(time.time()) - timestamp > max_age:
        return False

    # Verify client hash matches
    client_hash = core[10:26]
    expected_hash = hmac.new(secret, client_id.encode(), hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(client_hash, expected_hash):
        return False

    # Verify solution: SHA256(challenge + nonce) has 'difficulty' leading zero bits
    nonce_bytes = struct.pack(">Q", solution)
    hash_result = hashlib.sha256(challenge + nonce_bytes).digest()
    leading_zeros = _count_leading_zero_bits(hash_result)
    return leading_zeros >= difficulty


def _count_leading_zero_bits(data: bytes) -> int:
    """Count leading zero bits in bytes."""
    count = 0
    for byte in data:
        if byte == 0:
            count += 8
        else:
            # Count leading zeros in this byte
            count += byte.bit_length() ^ 7  # 8 - bit_length for non-zero
            break
    return count


# ---- RAM PoW (memory-hard) ----

RAM_VERSION = 1
RAM_PREFIX = b"pow:ram:"  # 8 bytes


def ram_challenge(
    secret: bytes, client_id: str, memory_kib: int, iterations: int
) -> bytes:
    """Generate a RAM PoW challenge for a client."""
    # memory_kib: memory in KiB (e.g., 1024 = 1 MiB)
    # iterations: number of passes over memory
    # Format: prefix(8) | version(1) | timestamp(8) | memory_kib(8) |
    # iterations(8) | client_hash(16) | random(8)
    timestamp = int(time.time())
    client_hash = hmac.new(secret, client_id.encode(), hashlib.sha256).digest()[:16]
    random_bytes = os.urandom(8)
    core = (
        struct.pack(">BQQQ", RAM_VERSION, timestamp, memory_kib, iterations)
        + client_hash
        + random_bytes
    )
    return RAM_PREFIX + core


def ram_verify(
    secret: bytes, client_id: str, challenge: bytes, proof: bytes, max_age: int = 3600
) -> bool:
    """Verify a RAM PoW solution."""
    if not challenge.startswith(RAM_PREFIX):
        return False
    prefix_len = len(RAM_PREFIX)
    core = challenge[prefix_len:]
    if (
        len(core) != 1 + 8 + 8 + 8 + 16 + 8
    ):  # version + timestamp + mem + iter + client_hash + random
        return False

    version = core[0]
    if version != RAM_VERSION:
        return False

    timestamp = struct.unpack(">Q", core[1:9])[0]
    if int(time.time()) - timestamp > max_age:
        return False

    memory_kib = struct.unpack(">Q", core[9:17])[0]
    iterations = struct.unpack(">Q", core[17:25])[0]
    client_hash = core[25:41]

    expected_hash = hmac.new(secret, client_id.encode(), hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(client_hash, expected_hash):
        return False

    # Verify the proof by recomputing the memory-hard function
    expected_proof = _ram_compute(core, memory_kib, iterations)
    return hmac.compare_digest(proof, expected_proof)


def _ram_compute(challenge_core: bytes, memory_kib: int, iterations: int) -> bytes:
    """Compute the memory-hard function. Returns 32-byte proof."""
    # Use a simple memory-hard function based on repeated hashing with large buffer
    # This is a simplified version - in production you'd use Argon2 or similar
    memory_bytes = memory_kib * 1024
    # Align to 64 bytes for efficiency
    memory_bytes = (memory_bytes // 64) * 64
    memory_bytes = max(memory_bytes, 64)

    # Initialize memory from challenge
    memory = bytearray(memory_bytes)
    # Fill with pseudo-random data derived from challenge
    seed = hashlib.sha256(challenge_core).digest()
    for i in range(0, memory_bytes, 32):
        chunk = hashlib.sha256(seed + struct.pack(">Q", i // 32)).digest()
        memory[i : i + 32] = chunk

    # Memory-hard mixing: each iteration reads/writes pseudo-random locations
    for _ in range(iterations):
        for i in range(0, memory_bytes, 64):
            # Use current memory content to determine next access pattern
            idx = struct.unpack(">Q", memory[i : i + 8])[0] % (memory_bytes // 64)
            mix_src = idx * 64
            # XOR the 64-byte blocks
            for j in range(64):
                memory[i + j] ^= memory[mix_src + j]

    # Final hash of memory
    return hashlib.sha256(memory).digest()


# ---- Unified interface ----


@dataclass
class PowConfig:
    """Proof of Work configuration. All zero means PoW is disabled."""

    cpu_difficulty: int = 0  # 0 = disabled, >0 = leading zero bits required
    ram_memory_kib: int = 0  # 0 = disabled, >0 = memory in KiB
    ram_iterations: int = 1  # number of passes over memory

    def cpu_enabled(self) -> bool:
        """True if CPU PoW is enabled."""
        return self.cpu_difficulty > 0

    def ram_enabled(self) -> bool:
        """True if RAM PoW is enabled."""
        return self.ram_memory_kib > 0

    def any_enabled(self) -> bool:
        """True if either PoW scheme is enabled."""
        return self.cpu_enabled() or self.ram_enabled()


def make_challenge(config: PowConfig, secret: bytes, client_id: str) -> dict | None:
    """Create a PoW challenge if any scheme is enabled. Returns None if disabled."""
    if not config.any_enabled():
        return None

    challenge = {}
    if config.cpu_enabled():
        challenge["cpu"] = {
            "challenge": cpu_challenge(secret, client_id, config.cpu_difficulty).hex(),
            "difficulty": config.cpu_difficulty,
        }
    if config.ram_enabled():
        challenge["ram"] = {
            "challenge": ram_challenge(
                secret, client_id, config.ram_memory_kib, config.ram_iterations
            ).hex(),
            "memory_kib": config.ram_memory_kib,
            "iterations": config.ram_iterations,
        }
    return challenge


def verify_solution(
    config: PowConfig,
    secret: bytes,
    client_id: str,
    pow_challenge: dict,
    solution: dict,
) -> bool:
    """Verify a PoW solution. Returns True if valid.
    pow_challenge is the dict from the offer with 'cpu' and/or 'ram' keys.
    solution is the dict from the registration request with 'cpu' and/or 'ram' keys.
    """
    if config.cpu_enabled():
        cpu_challenge_data = pow_challenge.get("cpu", {})
        cpu_challenge_hex = cpu_challenge_data.get("challenge")
        if not cpu_challenge_hex:
            return False
        cpu_sol = solution.get("cpu")
        if cpu_sol is None:
            return False
        try:
            challenge_bytes = bytes.fromhex(cpu_challenge_hex)
        except ValueError:
            return False
        if not cpu_verify(secret, client_id, challenge_bytes, cpu_sol):
            return False

    if config.ram_enabled():
        ram_challenge_data = pow_challenge.get("ram", {})
        ram_challenge_hex = ram_challenge_data.get("challenge")
        if not ram_challenge_hex:
            return False
        ram_sol = solution.get("ram")
        if ram_sol is None:
            return False
        try:
            challenge_bytes = bytes.fromhex(ram_challenge_hex)
        except ValueError:
            return False
        ram_proof = bytes.fromhex(ram_sol) if isinstance(ram_sol, str) else ram_sol
        if not ram_verify(secret, client_id, challenge_bytes, ram_proof):
            return False

    return True
