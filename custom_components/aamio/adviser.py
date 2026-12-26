"""Single-question setup advice. Never use a saved contact, service code or Home Assistant action."""

from dataclasses import dataclass
from threading import Event
from time import monotonic
import re

from aamio import ask
from aamio.client import AamioClient, DEFAULT_BOARD, DEFAULT_HOST
from aamio.crypto import unb64url
from nacl.bindings import crypto_core_ed25519_is_valid_point

from .planning import PlanError, checked, private


@dataclass(frozen=True, slots=True)
class Preview:
    """Nothing in this transient preview is read from a config entry."""

    recipient: str
    question: str


def _displayable(value, *, reply=False):
    # Both strings are shown inside a fenced plain-text block in HA Markdown.
    # Allow public documentation URLs in replies as inert code-block text.
    if reply and isinstance(value, str):
        value = re.sub(r'https://aamio\.at/docs(?:[/?#][A-Za-z0-9_./?#=&%-]*)?(?=$|[\s,:;!)\]}"\'])', '', value)
    return isinstance(value, str) and not re.search(
        r"[`<\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]|https?://",
        value, re.I,
    )


def kept(fields):
    """What the form may show again after an error. Never anything that looks like a key or a code."""
    question, link = fields.get("question"), fields.get("link")
    return {
        "question": question if isinstance(question, str) and not private(question) else "",
        "link": link if isinstance(link, str) and ask.LINK.fullmatch(link) else "",
    }


def prepare(mode, link, question):
    """Run in HA's executor. Only the default can make one HEAD request."""
    if mode not in ("default", "own"):
        raise PlanError("bot_off")
    if not _displayable(question):
        raise PlanError("bot_question")
    try:
        question = checked(question)
    except PlanError:
        raise PlanError("bot_question") from None
    if mode == "own":
        if not isinstance(link, str) or not ask.LINK.fullmatch(link):
            raise PlanError("bot_link")
    elif link:
        raise PlanError("bot_link")
    try:
        target = ask.lookup() if mode == "default" else link
        if not isinstance(target, str) or not ask.LINK.fullmatch(target):
            raise ValueError
        key = ask.partner_key(target)
        if not crypto_core_ed25519_is_valid_point(unb64url(key)):
            raise ValueError
        return Preview(ask.link_of(key), question)
    except Exception:
        # Never include a pasted value, a header or a network exception in the UI.
        raise PlanError("bot_unavailable" if mode == "default" else "bot_link") from None


class _OneQuestion(AamioClient):
    """Fixed public endpoints, no redirects, no new posts after cancellation."""

    def __init__(self, stop: Event):
        super().__init__(host=DEFAULT_HOST, board=DEFAULT_BOARD, timeout=10)
        self.stop = stop
        self.deadline = monotonic() + 120

    def http(self, method, url, body=None, headers=None, timeout=None, **kwargs):
        if method == "DELETE":
            timeout = 4
        else:
            remaining = self.deadline - monotonic()
            if self.stop.is_set() or remaining <= 0:
                raise PlanError("bot_timeout")
            timeout = min(timeout or self.timeout, remaining)
        return super().http(method, url, body, headers, timeout, **kwargs)

    def read(self, w, read_key, after=0, wait=0):
        return super().read(w, read_key, after=after, wait=wait, limit=16, max_bytes=262144)


def answer(preview: Preview, stop: Event):
    """Run synchronously in HA's executor. Only the exact confirmed question leaves."""
    if stop.is_set() or not isinstance(preview, Preview):
        raise PlanError("bot_expired")
    # Recheck the pinned link. This path never looks up /ask, even after a failure.
    preview = prepare("own", preview.recipient, preview.question)
    try:
        client = _OneQuestion(stop)
        notes = []
        result = ask.ask(preview.recipient, preview.question, host=DEFAULT_HOST,
                         wait=120, client=client, notes=notes)
        if result is None or stop.is_set():
            raise PlanError("bot_timeout")
        if (result.get("kind") != "answer" or result.get("via") != "door"
                or ask.link_of(result["partner"]) != preview.recipient):
            raise PlanError("bot_failed")
        # A backtick would close the plain-text block the reply is shown in.
        text = result["text"].replace("`", "'") if isinstance(result["text"], str) else None
        if not _displayable(text, reply=True):
            raise PlanError("bot_output")
        try:
            text = checked(text, 3000)
        except PlanError:
            raise PlanError("bot_output") from None
        # Any warnings (including cleanup failure) are described generically.
        return text, bool(notes)
    except PlanError:
        raise
    except Exception:
        raise PlanError("bot_failed") from None
