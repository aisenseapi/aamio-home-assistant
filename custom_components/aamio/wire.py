"""Async aamio-v1 transport for one contact, compatible with Node-RED Ask & Wait."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import string
from typing import TYPE_CHECKING

from nacl.exceptions import CryptoError
from nacl.public import Box
from nacl.signing import SigningKey, VerifyKey

from .pairing import validate_keys

if TYPE_CHECKING:
    from aiohttp import ClientSession

_ORIGIN = "https://aamio.at/"
_ADDRESS = re.compile(r"[a-z2-7]{20}")
_MAX_RESPONSE = 512 * 1024
_HTTP_ERRORS = {
    403: "denied", 404: "not_found", 410: "not_found",
    428: "unsupported_gate", 429: "rate_limited",
}


class WireError(Exception):
    """Only a fixed error code may reach HA traces or logs."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    if not isinstance(text, str):
        raise ValueError
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if _b64(raw) != text:
        raise ValueError
    return raw


def _json(value: dict) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _signed(address: str, digest: str) -> bytes:
    return f"aamio-v1\n{address}\n{digest}".encode("ascii")


def _check_text(text: str) -> None:
    try:
        if isinstance(text, str) and text.strip() and len(text.encode("utf-16-le")) <= 11200:
            return
    except UnicodeError:
        pass
    raise WireError("invalid_text")


def _remaining(value: str | None, default: int) -> int:
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise WireError("invalid_response")
    return int(value)


class Wire:
    """Use one pinned recipient. Never post to Board or follow a supplied URL."""

    def __init__(self, session: ClientSession, seed: str, person: str, address: str = "") -> None:
        try:
            seed, person = validate_keys(seed, person)
            if address != "" and not _ADDRESS.fullmatch(address):
                raise ValueError
            self._signer = SigningKey(bytes.fromhex(seed))
            self._peer = VerifyKey(_decode(person))
            self._box = Box(self._signer.to_curve25519_private_key(), self._peer.to_curve25519_public_key())
        except (TypeError, ValueError, CryptoError):
            raise WireError("invalid_contact") from None
        self._session = session
        self._person = person
        self._address = address
        self._key = _b64(bytes(self._signer.verify_key))
        self._own_tag = _digest(bytes(self._signer.verify_key))[:8]
        self._peer_hash = _digest(bytes(self._peer))

    async def _request(
        self, method: str, path: str, *, headers: dict | None = None,
        body: bytes | None = None, timeout: float = 12,
    ) -> tuple[dict, str | None]:
        posting = method == "POST" and path != "p/lookup"
        request_headers = {"Accept": "application/json", **(headers or {})}
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        try:
            async with asyncio.timeout(timeout):
                async with self._session.request(
                    method, _ORIGIN + path, data=body, headers=request_headers,
                    allow_redirects=False, timeout=timeout,
                ) as response:
                    if response.status not in (200, 201):
                        fallback = "unconfirmed" if posting else "offline"
                        raise WireError(_HTTP_ERRORS.get(response.status, fallback))
                    raw = bytearray()
                    async for block in response.content.iter_chunked(16384):
                        if len(raw) + len(block) > _MAX_RESPONSE:
                            raise ValueError
                        raw.extend(block)
                    data = json.loads(raw.decode())
                    if not isinstance(data, dict) or data.get("error") or data.get("isError"):
                        raise ValueError
                    return data, response.headers.get("X-Seconds-Left")
        except WireError:
            raise
        except (ValueError, RecursionError):
            raise WireError("unconfirmed" if posting else "invalid_response") from None
        except Exception:
            # Transport exceptions can contain request URLs or private headers.
            raise WireError("unconfirmed" if posting else "offline") from None

    async def _destination(self) -> str:
        if self._address:
            return self._address
        data, _ = await self._request(
            "POST", "p/lookup", body=_json({"prefixes": [self._peer_hash[:8]]})
        )
        rows = data.get("matches")
        if not isinstance(rows, list):
            raise WireError("invalid_response")
        matches = [
            row["w"] for row in rows if isinstance(row, dict)
            and row.get("key") == self._person and row.get("hash") == self._peer_hash
            and type(row.get("expire_at")) is int and row["expire_at"] > 0
            and isinstance(row.get("w"), str) and _ADDRESS.fullmatch(row["w"])
        ]
        if len(matches) != 1:
            raise WireError("not_found")
        return matches[0]

    async def _deliver(self, address: str, content: dict, deadline: float | None = None, *, before_post=None) -> None:
        gate, left = await self._request("GET", address + "/gate")
        if _remaining(left, 2) <= 1:
            raise WireError("not_found")
        # Advice is optional. Stop on mandatory conditions or unfamiliar gate fields.
        if (
            gate.get("require", {}) != {}
            or not isinstance(gate.get("advise", {}), dict)
            or gate.keys() - {"require", "advise"}
        ):
            raise WireError("unsupported_gate")
        payload = _json({**content, "app": "Home Assistant", "from": self._own_tag})
        sealed = self._box.encrypt(payload)
        body = _json({
            "e2ee": "nacl.box.v1", "to": self._peer_hash[:8],
            "nonce": _b64(sealed.nonce), "ct": _b64(sealed.ciphertext),
        })
        digest = _digest(body)
        signature = self._signer.sign(_signed(address, digest)).signature
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        if before_post is not None:
            before_post()
        # A lost receipt must not result in a second delivery.
        ack, _ = await self._request(
            "POST", address, body=body, headers={"X-Key": self._key, "X-Sig": _b64(signature)}
        )
        if (ack.get("sha256") != digest or ack.get("verified") is not True
                or ack.get("sealed") is False or ack.get("w", address) != address):
            raise WireError("unconfirmed")

    async def send(self, text: str) -> dict:
        """Confirm acceptance by aamio, not delivery to a human."""
        _check_text(text)
        await self._deliver(await self._destination(), {"text": text})
        return {"status": "sent"}

    def _answer(self, address: str, row: dict, decision: bool) -> dict | None:
        if row.get("from") != self._person or not isinstance(row.get("body"), str):
            return None
        try:
            digest = _digest(row["body"].encode())
            if digest != row.get("sha256"):
                return None
            self._peer.verify(_signed(address, digest), _decode(row.get("sig")))
            envelope = json.loads(row["body"])
            if (not isinstance(envelope, dict) or envelope.get("e2ee") != "nacl.box.v1"
                    or envelope.get("to") != self._own_tag):
                return None
            payload = self._box.decrypt(_decode(envelope.get("ct")), _decode(envelope.get("nonce")))
            content = json.loads(payload.decode())
            if (not isinstance(content, dict) or "data" in content
                    or content.get("from", self._peer_hash[:8]) != self._peer_hash[:8]):
                return None
            answer = content.get("text")
            prefix = address[:6].upper() + " "
            if (not isinstance(answer, str) or len(answer.encode("utf-16-le")) > 12000
                    or not answer.startswith(prefix)):
                return None
            value = answer[len(prefix):]
            if decision:
                if value not in ("YES", "NO"):
                    return None
                return {"status": value.lower(), "approved": value == "YES", "text": value}
            if value.strip():
                return {"status": "answered", "approved": False, "text": value.strip()}
        except (CryptoError, TypeError, ValueError, RecursionError):
            # An invalid row cannot obscure a valid answer later in the same page.
            pass
        return None

    async def _read(
        self, address: str, read: str, instance: str, start: int, expires: int,
        deadline: float, decision: bool,
    ) -> dict:
        clock = asyncio.get_running_loop().time
        cursor = 0
        while clock() < deadline:
            wait = min(25, max(1, int(deadline - clock())))
            data, _ = await self._request(
                "GET", f"{address}/after/{cursor}/wait/{wait}", timeout=wait + 5,
                headers={"X-Read": read, "X-Limit": "16", "X-Max-Bytes": "262144"},
            )
            rows, end = data.get("messages"), data.get("next")
            if (data.get("exists") is not True or data.get("reset") or data.get("too_large")
                    or data.get("instance") != instance or data.get("w", address) != address
                    or not isinstance(rows, list) or len(rows) > 16
                    or type(end) is not int or not cursor <= end <= 1000
                    or (data.get("more") and end == cursor)):
                raise WireError("changed")
            for row in rows:
                if (not isinstance(row, dict) or type(row.get("seq")) is not int
                        or not cursor < row["seq"] <= end):
                    raise WireError("changed")
                cursor = row["seq"]
                at = row.get("at")
                if type(at) is not int or not start <= at < expires:
                    continue
                result = self._answer(address, row, decision)
                if result and clock() < deadline:
                    return result
            if cursor != end:
                raise WireError("changed")
            if not rows:
                await asyncio.sleep(0.5)
        raise TimeoutError

    async def ask(self, text: str, seconds: int = 120, decision: bool = True, *, before_post=None) -> dict:
        """Open a restricted inbox per request. A plain text answer never grants approval."""
        _check_text(text)
        if type(seconds) is not int or not 10 <= seconds <= 300:
            raise WireError("invalid_timeout")
        if not isinstance(decision, bool):
            raise WireError("invalid_text")
        destination = await self._destination()
        read = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(26))
        address = base64.b32encode(hashlib.sha256(read.encode()).digest()).decode()[:20].lower()
        ttl = seconds + 60
        clock = asyncio.get_running_loop().time
        opened = clock()
        try:
            data, left = await self._request(
                "PUT", address, headers={"X-Read": read, "X-Allow": self._person, "X-TTL": str(ttl)}
            )
            end, instance = data.get("expire_at"), data.get("instance")
            remaining = _remaining(left, ttl)
            if (data.get("w", address) != address or not isinstance(instance, str) or not instance
                    or type(end) is not int or end <= ttl or data.get("ttl", ttl) != ttl
                    or data.get("created_at", end - ttl) != end - ttl
                    or data.get("allow") != [self._person] or not 60 < remaining <= ttl):
                raise WireError("changed")
            # Compare service times to service times. Use monotonic time for local waits.
            deadline = min(opened + seconds, clock() + remaining - 60)
            code = address[:6].upper()
            trailer = (f"Reply {code} YES or {code} NO" if decision
                       else f"Start your reply with {code} followed by a space and your answer")
            if clock() >= deadline:
                raise TimeoutError
            async with asyncio.timeout_at(deadline):
                await self._deliver(destination, {
                    "text": f"{text.strip()}\n\n{trailer} within {seconds} seconds.",
                    "reply_to": address, "reply_to_expires_at": end - 60,
                }, deadline, before_post=before_post)
                result = await self._read(
                    address, read, instance, end - ttl, end - 60, deadline, decision
                )
        except TimeoutError:
            result = {"status": "timeout", "approved": False, "text": ""}
        finally:
            cleanup = "unconfirmed"
            try:
                ack, _ = await self._request("DELETE", address, headers={"X-Read": read}, timeout=4)
                if ack.get("deleted") is True:
                    cleanup = "closed"
            except WireError:
                pass  # A failed cleanup expires after the short service TTL.
        return {**result, "cleanup": cleanup}
