"""Run Home Assistant review against two real Node-RED responders, completely offline."""

import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import unittest

from nacl.signing import SigningKey

from custom_components.aamio.planning import review
from custom_components.aamio.wire import Wire
from clients import needs_node_red


class Reply:
    def __init__(self, status, data):
        self.status = status
        self.headers = {}
        self.content = self
        self.body = json.dumps(data).encode()

    async def iter_chunked(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]


@needs_node_red
class InteropTest(unittest.IsolatedAsyncioTestCase):
    """Keep all HTTP traffic inside a private Node process with FakeAamio."""

    async def exchange(self, **message):
        async with asyncio.timeout(5):
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            await self.process.stdin.drain()
            return json.loads(await self.process.stdout.readline())

    @asynccontextmanager
    async def request(self, method, url, *, headers, data, allow_redirects, timeout):
        self.assertTrue(url.startswith("https://aamio.at/"))
        self.assertFalse(allow_redirects)
        result = await self.exchange(
            method=method, path=url.split("/", 3)[3],
            headers=headers, body=data.decode() if data else None,
        )
        yield Reply(**result)

    def worker(self, role):
        seed = hashlib.sha256(("sample-home-assistant-" + role).encode()).hexdigest()
        agent = SigningKey(hashlib.sha256(("sample-node-red-" + role).encode()).digest())
        person = base64.urlsafe_b64encode(bytes(agent.verify_key)).decode().rstrip("=")
        io = Wire(self, seed, person, self.addresses.get(role, ""))

        async def ask(prompt, seconds):
            result = await io.ask(prompt, seconds, decision=False)
            self.assertEqual(result["status"], "answered")
            self.assertFalse(result["approved"])
            self.assertEqual(result["cleanup"], "closed")
            return result["text"]

        return ask

    async def test_three_pass_review(self):
        await self.run_review("auto")

    async def test_private_routes_without_presence(self):
        await self.run_review("custom")

    async def run_review(self, route):
        self.process = await asyncio.create_subprocess_exec(
            "node", str(Path(__file__).with_name("agent_bridge.mjs")), route,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        try:
            self.addresses = await self.exchange(method="fixture") if route == "custom" else {}
            progress = []
            result = await review(
                "The workshop needs 19 lamps and has 12. Write a stock update.",
                self.worker("writer"), self.worker("reviewer"), 3, 15, progress.append,
            )
            self.assertEqual(progress, ["draft", "review", "revision"])
            self.assertEqual(result["status"], "revised")
            self.assertEqual(result["draft"], "The workshop has 12 lamps.")
            self.assertEqual(result["review"], "Mention that 7 lamps are missing.")
            self.assertEqual(result["text"], "The workshop has 12 lamps. We need 7 more for the workshop.")
            self.assertFalse(result["approved"])
            summary = await self.exchange(stop=True)
            self.assertEqual(summary, {
                "failed": False, "rounds": progress, "replies": 3,
                "posts": 6, "sealed": 6, "open": 0,
            })
        finally:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
                self.fail("Offline fixture did not stop")
        self.assertEqual(self.process.returncode, 0)
