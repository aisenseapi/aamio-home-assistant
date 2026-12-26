"""Read an aamio service identity and its one intended contact locally."""

import base64
import hashlib
import hmac
import re

from nacl.bindings import crypto_core_ed25519_is_valid_point
from nacl.signing import SigningKey


def _public_text(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")


def validate_keys(seed: str, person: str) -> tuple[str, str]:
    """Validate both fields before storing a contact or opening an inbox."""
    if (
        not isinstance(seed, str)
        or not isinstance(person, str)
        or not re.fullmatch(r"[a-fA-F0-9]{64}", seed)
        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", person)
    ):
        raise ValueError("invalid_code")
    peer = base64.urlsafe_b64decode(person + "=")
    if (
        _public_text(peer) != person
        or not crypto_core_ed25519_is_valid_point(peer)
        or bytes(SigningKey(bytes.fromhex(seed)).verify_key) == peer
    ):
        raise ValueError("invalid_code")
    return seed.lower(), person


def decode_code(code: str) -> tuple[str, str]:
    """Decode a browser's v1 service code. The checksum catches copy errors."""
    if not isinstance(code, str):
        raise ValueError("invalid_code")
    compact = "".join(code.split())
    if not re.fullmatch(r"aamio1[a-z2-7]{109}", compact, re.ASCII | re.IGNORECASE):
        raise ValueError("invalid_code")
    encoded = compact[6:].upper().encode("ascii") + b"==="
    raw = base64.b32decode(encoded)
    # Python accepts a nonzero spare bit in the last character.
    if base64.b32encode(raw) != encoded:
        raise ValueError("invalid_code")
    seed, person = raw[:32].hex(), _public_text(raw[32:64])
    check = hashlib.sha256(f"aamio-connect-v1\n{seed}\n{person}".encode("ascii"))
    if not hmac.compare_digest(check.digest()[:4], raw[64:]):
        raise ValueError("invalid_code")
    return validate_keys(seed, person)
