"""Offline HA HTTP transport tests against aamio for Node-RED and the browser extension."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from custom_components.aamio.wire import Wire, WireError
from clients import needs_node_red


class Response:
    def __init__(self, status, data):
        self.status = status
        self.headers = {}
        self.content = self
        self.body = json.dumps(data).encode()

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset:offset + size]


@needs_node_red
class WireTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bridge = subprocess.Popen(
            ["node", str(Path(__file__).with_name("bridge.mjs"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8",
        )
        self.addCleanup(self.stop)
        self.connection = json.loads(self.bridge.stdout.readline())
        self.address = self.connection.pop("address")
        self.wire = Wire(self, **self.connection)
        self.methods = []
        self.choice = "YES"
        self.mutate = None

    def stop(self):
        self.bridge.stdin.close()
        try:
            if self.bridge.wait(timeout=5):
                self.fail("Offline JS fixture exited abnormally")
        except subprocess.TimeoutExpired:
            self.bridge.kill()
            self.bridge.wait()
            self.fail("Offline JS fixture did not exit")
        finally:
            self.bridge.stdout.close()

    @asynccontextmanager
    async def request(self, method, url, *, headers, data, allow_redirects, timeout):
        self.assertTrue(url.startswith("https://aamio.at/"))
        self.assertFalse(allow_redirects)
        self.assertLessEqual(timeout, 30)
        path = url.split("/", 3)[3]
        self.methods.append("lookup" if path == "p/lookup" else method)
        if method == "POST" and path != "p/lookup":
            self.assertNotIn("Sealed example", data.decode())
        query = dict(method=method, path=path, headers=headers,
                     body=data.decode() if data else None, choice=self.choice)
        self.bridge.stdin.write(json.dumps(query) + "\n")
        self.bridge.stdin.flush()
        result = json.loads(self.bridge.stdout.readline())
        if result.get("error"):
            self.fail("JS refused a message")
        response = Response(result["status"], result["data"])
        if self.mutate:
            response = self.mutate(self.methods[-1], path, result["data"]) or response
        yield response

    async def test_custom_send(self):
        wire = Wire(self, address=self.address, **self.connection)
        self.assertEqual(await wire.send("Sealed example"), {"status":"sent"})
        self.assertEqual(self.methods, ["GET", "POST"])

    async def test_delivery_gates(self):
        cases = Path(__file__).with_name("delivery-gates.json")
        wire = Wire(self, address=self.address, **self.connection)
        for case in json.loads(cases.read_bytes()):
            with self.subTest(gate=case["gate"]):
                self.methods.clear()
                def alter(method, path, data):
                    if path == self.address + "/gate":
                        return Response(200, case["gate"])
                self.mutate = alter
                if case["accept"]:
                    self.assertEqual(await wire.send("Sealed example"), {"status": "sent"})
                    self.assertEqual(self.methods, ["GET", "POST"])
                else:
                    with self.assertRaisesRegex(WireError, "unsupported_gate"):
                        await wire.send("Sealed example")
                    self.assertEqual(self.methods, ["GET"])

    async def test_auto_browser_and_node_red(self):
        for self.choice in ("YES", "NO", "text"):
            self.methods.clear()
            answer = await self.wire.ask("Test?", 10, self.choice != "text")
            self.assertEqual(answer["cleanup"], "closed")
            self.assertEqual(answer["status"], "answered" if self.choice == "text" else self.choice.lower())
            self.assertEqual(answer["approved"], self.choice == "YES")
            self.assertEqual(self.methods, ["lookup", "PUT", "GET", "POST", "GET", "DELETE"])

    async def test_refuse_invalid_settings_locally(self):
        for bad in (None, -1, True, 9, 301):
            with self.assertRaisesRegex(WireError, "invalid_timeout"):
                await self.wire.ask("Sample", bad)
        with self.assertRaisesRegex(WireError, "invalid_contact"):
            Wire(self, address="https://sample.invalid", **self.connection)
        with self.assertRaisesRegex(WireError, "invalid_text"):
            await self.wire.send(" ")
        self.assertEqual(self.methods, [])

    async def test_reject_invalid_signature_digest_sender_and_late_rows(self):
        self.choice = "NO"
        def alter(method, path, data):
            if "/wait/" in path:
                final = data["messages"][-1]
                invalid = [{**final, **change} for change in (
                    {"sig":"bad"}, {"from":"bad"}, {"sha256":"bad"}, {"at":final["at"]+10}
                )]
                for index, row in enumerate(invalid):
                    row["seq"] = index + 1
                data["messages"] = invalid + [{**final, "seq":len(invalid)+1}]
                data["next"] = len(invalid)+1
                return Response(200, data)
        self.mutate = alter
        with patch.object(self.wire, "_answer", wraps=self.wire._answer) as read:
            self.assertEqual((await self.wire.ask("Test?", 10))["status"], "no")
            self.assertEqual(read.call_count, 4)

    async def test_unconfirmed_delivery_is_never_repeated(self):
        def alter(method, path, data):
            if method == "POST":
                return Response(201, {**data, "verified":False})
        self.mutate = alter
        with self.assertRaisesRegex(WireError, "unconfirmed"):
            await self.wire.ask("Test?", 10)
        self.assertEqual(self.methods.count("POST"), 1)
        self.assertEqual(self.methods[-1], "DELETE")

    async def test_cancel_and_timeout_cleanup(self):
        for error in (asyncio.CancelledError, TimeoutError):
            with patch.object(self.wire, "_read", side_effect=error):
                if error is asyncio.CancelledError:
                    with self.assertRaises(asyncio.CancelledError):
                        await self.wire.ask("Test?", 10)
                else:
                    result = await self.wire.ask("Test?", 10)
                    self.assertFalse(result["approved"])
                    self.assertEqual(result["status"], "timeout")
                self.assertEqual(self.methods[-1], "DELETE")

    async def test_corrupt_response_and_private_data(self):
        for bad, expected in [
            (Response(302, {}), "offline"), (Response(403, {}), "denied"),
            (Response(200, {"matches":[]}), "not_found"),
            (Response(200, {"private_marker":"_"*530000}), "invalid_response"),
        ]:
            self.mutate = lambda method, path, data: bad
            with self.assertRaises(WireError) as failure:
                await self.wire.send("Sealed example")
            self.assertEqual(str(failure.exception), expected)
        self.assertNotIn("POST", self.methods)

    async def test_changed_inbox_rejected(self):
        def alter(method, path, data):
            if "/wait/" in path:
                return Response(200, {**data,"instance":"different"})
        self.mutate = alter
        with self.assertRaisesRegex(WireError, "changed"):
            await self.wire.ask("Test?", 10)
        self.assertEqual(self.methods[-1], "DELETE")

    async def test_wrong_allowlist_or_gate_stops_before_post(self):
        for bad_step, expected in (("PUT", "changed"), ("GET", "unsupported_gate")):
            self.methods.clear()
            def alter(method, path, data):
                if method == bad_step:
                    return Response(200, {**data, "allow": []})
            self.mutate = alter
            with self.assertRaisesRegex(WireError, expected):
                await self.wire.ask("Test?", 10)
            self.assertNotIn("POST", self.methods)
            self.assertEqual(self.methods[-1], "DELETE")

    async def test_unconfirmed_cleanup_never_repeats_a_post(self):
        def alter(method, path, data):
            if method == "DELETE":
                raise OSError("private_marker")
        self.mutate = alter
        reply = await self.wire.ask("Test?", 10)
        self.assertEqual(reply["cleanup"], "unconfirmed")
        self.assertNotIn("private_marker", str(reply))
        self.assertEqual(self.methods.count("POST"), 1)
