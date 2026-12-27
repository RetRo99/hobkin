"""Pairs phones: a 6-digit code shown in Home Assistant buys the phone its own token. Only token hashes are stored."""
import asyncio
import hashlib
import hmac
import json
import pathlib
import secrets
import time

CODE_TTL_S = 300
ID_LENGTH = 16
MAX_TRIES = 5
MAX_MISSES = 20  # over all codes: patient guessing ends here, until the add-on restarts
NEW_CODE_EVERY_S = 30  # nobody on the network can flood Home Assistant with notifications


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # tokens are 256 random bits, so a plain hash is enough


def prove(key: str, who: str, phone_nonce: str, home_nonce: str) -> str:
    return hmac.new(key.encode(), f"hobkin:{who}:{phone_nonce}:{home_nonce}".encode(), hashlib.sha256).hexdigest()


async def shake_hands(ws, keys: list[str]) -> str | None:
    """
    For the unencrypted home network, where the token itself must never be sent: both sides prove that they know it.
    The phone names itself in a header; the key is the token's hash. Returns the phone's id, or None.
    """
    phone_id, _, phone_nonce = ws.request.headers.get("Hobkin-Hello", "").partition(":")
    key = next((k for k in keys if hmac.compare_digest(k[:ID_LENGTH].encode(), phone_id.encode())), None)
    if not key or len(phone_nonce) < 32:
        return None
    home_nonce = secrets.token_hex(16)
    await ws.send(json.dumps({"type": "challenge", "nonce": home_nonce, "proof": prove(key, "home", phone_nonce, home_nonce)}))
    try:
        answer = json.loads(await asyncio.wait_for(ws.recv(), 10))
        proof = str(answer.get("proof", ""))
    except (TimeoutError, ValueError, AttributeError):
        return None
    return phone_id if hmac.compare_digest(prove(key, "phone", phone_nonce, home_nonce).encode(), proof.encode()) else None


class Pairing:
    def __init__(self, path: pathlib.Path, clock=time.monotonic):
        self.path, self.clock = path, clock
        self.code, self.made_at, self.tries, self.misses = "", float("-inf"), 0, 0

    def _phones(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return []

    @property
    def locked(self) -> bool:
        return self.misses >= MAX_MISSES

    def new_code(self) -> str | None:
        """A fresh code to show in Home Assistant, or None when one was made moments ago or pairing is locked."""
        if self.locked or self.clock() - self.made_at < NEW_CODE_EVERY_S:
            return None
        self.code, self.made_at, self.tries = f"{secrets.randbelow(10**6):06d}", self.clock(), 0
        return self.code

    def redeem(self, code: str, name: str) -> str | None:
        """The phone's token when the code is right. A code works once and dies after MAX_TRIES or CODE_TTL_S."""
        if self.locked or not self.code or self.clock() - self.made_at > CODE_TTL_S:
            return None
        self.tries += 1
        ok = hmac.compare_digest(self.code.encode(), code.encode())
        if ok or self.tries >= MAX_TRIES:
            self.code = ""
        if not ok:
            self.misses += 1
            return None
        self.misses = 0
        self.made_at = float("-inf")  # the next phone may ask at once
        token = secrets.token_urlsafe(32)
        phones = self._phones() + [{"name": name[:40], "token_sha256": _hash(token), "paired": int(time.time())}]
        self._save(phones)
        return token

    def _save(self, phones: list[dict]):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(phones, ensure_ascii=False))
        tmp.replace(self.path)

    def knows(self, token: str) -> bool:
        return self.id_of(token) is not None

    def id_of(self, token: str) -> str | None:
        """A name for the phone that is safe to show to other phones."""
        h = _hash(token)
        return next((h[:ID_LENGTH] for p in self._phones() if hmac.compare_digest(h, p["token_sha256"])), None)

    def keys(self) -> list[str]:
        return [p["token_sha256"] for p in self._phones()]

    def listed(self) -> list[dict]:
        return [{"id": p["token_sha256"][:ID_LENGTH], "name": p["name"], "paired": p["paired"]} for p in self._phones()]

    def remove(self, phone_id: str):
        self._save([p for p in self._phones() if p["token_sha256"][:ID_LENGTH] != phone_id])
