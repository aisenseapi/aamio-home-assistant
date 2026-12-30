"""Offline check of the installed aamio Python SDK, without any network or HA profile."""

import asyncio
import json
import os
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aamio import ask
from aamio.client import AamioClient, DEFAULT_BOARD, DEFAULT_HOST
from aamio.crypto import Keys, board_signing_input, sha256hex, thread_signing_input, verify
from custom_components.aamio import adviser
from custom_components.aamio.planning import PlanError, setup_prompt

GOAL = "How can I ask whether a neighbour can check the garage?"
DOOR = "d" * 20
POST = "g" * 20


class Service:
    """Answer over a fresh temporary door using real signing, verification and sealing."""

    def __init__(self, text="YES"):
        self.keys = Keys.generate()
        self.link = ask.link_of(self.keys.public)
        self.writes = []
        self.removals = []
        self.observed_keys = []
        self.text = text
        self.error = False
        self.fail_cleanup = False
        self.lost_ack = False
        self.gate_instance = None
        self.door_failure = None
        self.door_expectations = []
        self.cancel = None
        self.question = None
        self.w = None
        self.contact = None

    def signed_row(self, content, keys=None, valid=True):
        signer = keys or self.keys
        envelope = signer.seal(self.contact, json.dumps(content).encode())
        return {
            "body": envelope, "from": signer.public, "sha256": sha256hex(envelope),
            "sig": signer.sign(thread_signing_input(self.w, envelope)) if valid else "x",
            "verified": True,
        }

    def http(self, method, url, body=None, headers=None, timeout=None, **options):
        if method == "PUT":
            self.w = url.removeprefix(DEFAULT_HOST + "/")
            assert len(self.w) == 20 and body["ttl"] == 900
            return 201, {"w": self.w}
        if url == DEFAULT_BOARD + "/.well-known/aamio-board.json":
            return 200, {"work": {"advise_bits": 1}}
        if method == "DELETE":
            assert url in (DEFAULT_HOST + "/" + self.w, DEFAULT_BOARD + "/" + POST)
            self.removals.append(url)
            return (503 if self.fail_cleanup else 200), {}
        if method == "POST" and url == DEFAULT_BOARD + "/":
            self.contact = headers["X-Key"]
            self.observed_keys.append(self.contact)
            assert verify(self.contact, board_signing_input(self.contact, body), headers["X-Sig"])
            self.writes.append(body)
            assert json.loads(body)["w"] == self.w and GOAL not in body
            return 201, {"id": POST}
        if method == "GET" and url.startswith(DEFAULT_HOST + "/" + self.w + "/after/"):
            assert headers["X-Max-Bytes"] == "262144" and headers["X-Limit"] == "16"
            if self.question is None:
                hello = {"post": POST, "reply_to": DOOR, "data": {"ollama":{"v":1,"kind":"hello"}}}
                rows = [self.signed_row({**hello,"post":"wrong","reply_to":"b"*20}), self.signed_row(hello)]
                offset = 0
            else:
                data = {"v":1, "kind":"error" if self.error else "answer", "id":self.question["data"]["ollama"]["id"]}
                answer = {"data":{"ollama":data}, "re":sha256hex(self.writes[-1]),"text":self.text}
                wrong = {**answer, "text":"wrong"}
                rows = [self.signed_row(wrong,valid=False), self.signed_row(wrong,Keys.generate()),
                        self.signed_row({**wrong,"re":"a"*64}),
                        self.signed_row({**wrong,"data":{"ollama":{**data,"id":"bogus"}}}),
                        self.signed_row(answer)]
                offset = 2
            return 200, {"messages":[dict(r,seq=i+offset+1) for i,r in enumerate(rows)]}
        if url == DEFAULT_HOST + "/" + DOOR + "/gate":
            if self.cancel:
                self.cancel.set()
            gate_headers = {"x-seconds-left": "60"}
            if self.gate_instance is not None:
                gate_headers["x-instance"] = self.gate_instance
            return 200, {}, gate_headers
        if method == "POST" and url == DEFAULT_HOST + "/" + DOOR:
            assert verify(self.contact,thread_signing_input(DOOR, body), headers["X-Sig"])
            assert GOAL not in body
            self.door_expectations.append(headers.get("X-Expect"))
            if self.door_failure is not None:
                return self.door_failure, {}
            self.question = json.loads(self.keys.open(self.contact, body))
            self.writes.append(body)
            return (0 if self.lost_ack else 201), {}
        raise AssertionError('Unexpected route')


class AdviceWire(unittest.TestCase):
    def setUp(self):
        for name in ("urllib.request.OpenerDirector.open","http.client.HTTPSConnection.request"):
            blocker = patch(name, side_effect=AssertionError('No live request'))
            blocker.start()
            self.addCleanup(blocker.stop)
        self.bot = Service()
        self.preview = adviser.prepare("own", self.bot.link, GOAL)

    def test_off_private_and_malformed_inputs_never_resolve(self):
        with patch.object(ask,"lookup") as lookup:
            for mode,link in [("off",None),("own",ask.ALIAS),("own",self.bot.keys.public),
                              ("own", self.bot.link + "/"),("own", self.bot.link.replace(".at/",".at.fake/")),
                              ("own", ask.link_of(Keys.generate().public).split("#")[0]+self.bot.link[self.bot.link.index("#"):]),
                              ("own",ask.link_of("A"*43)),("default",self.bot.link)]:
                with self.assertRaises(PlanError):
                    adviser.prepare(mode,link,GOAL)
            for question in ["", "aamio1"+"a "*109, "https://aamio.at/secret", "<img src=x>", "```",
                             "{{ sensor.name }}", "x"*1201, "value "+self.bot.keys.public, "\u202ehide"]:
                with self.assertRaisesRegex(PlanError,"bot_question"):
                    adviser.prepare("default",None,question)
            lookup.assert_not_called()

    def test_invalid_alias_cannot_become_a_direct_key_or_other_host(self):
        for value in ["",ask.ALIAS,"https://example.org",self.bot.keys.public,self.bot.link+"?rebind=1"]:
            with patch.object(ask,"lookup",return_value=value):
                with self.assertRaisesRegex(PlanError,"bot_unavailable"):
                    adviser.prepare("default",None,GOAL)

    def test_default_lookup_is_pinned_and_real_sdk_discards_foreign_rows(self):
        with patch.dict(os.environ,AAMIO_HOST="https://invalid",AAMIO_BOARD="https://invalid"), \
             patch.object(ask,"lookup",return_value=self.bot.link) as lookup, \
             patch.object(AamioClient,"http",side_effect=self.bot.http):
            preview = adviser.prepare("default",None,GOAL)
            lookup.return_value = ask.link_of(Keys.generate().public)
            self.assertEqual(adviser.answer(preview,Event()),("YES",False))
            lookup.assert_called_once_with()
        self.assertEqual(self.bot.question["text"],preview.question)
        self.assertEqual(set(self.bot.question),{"text","reply_to","data"})
        self.assertEqual(len(self.bot.writes),2)
        self.assertEqual(len(self.bot.removals),2)

    def test_own_bot_never_falls_back_or_reuses_the_key(self):
        self.bot.text="See https://aamio.at/docs/examples#choose-bot"
        keys=[]
        for _ in range(2):
            service=Service(self.bot.text)
            service.keys=self.bot.keys
            with patch.object(ask,"lookup") as lookup, patch.object(AamioClient,"http",side_effect=service.http):
                self.assertEqual(adviser.answer(self.preview,Event()),(service.text,False))
                keys.extend(service.observed_keys)
                lookup.assert_not_called()
        self.assertEqual(len(set(keys)),2)

    def test_unknown_ack_and_failed_cleanup_never_repeat(self):
        self.bot.lost_ack=self.bot.fail_cleanup=True
        with patch.object(AamioClient,"http",side_effect=self.bot.http):
            self.assertEqual(adviser.answer(self.preview,Event()),("YES",True))
        self.assertEqual(len(self.bot.removals),2)
        self.assertEqual(len(self.bot.writes),2)

    def test_door_closed_or_replaced_after_gate_never_retries(self):
        instance = "abcd2345efgh6723"
        for advertised, expected, status in (
            (None, "open", 404),
            ("invalid", "open", 410),
            (instance, instance, 410),
            (instance, instance, 412),
        ):
            with self.subTest(instance=advertised, status=status):
                service = Service()
                service.gate_instance = advertised
                service.door_failure = status
                preview = adviser.prepare("own", service.link, GOAL)
                with patch.object(ask, "lookup") as lookup, \
                     patch.object(AamioClient, "http", side_effect=service.http):
                    with self.assertRaisesRegex(PlanError, "^bot_failed$"):
                        adviser.answer(preview, Event())
                    lookup.assert_not_called()
                self.assertEqual(service.door_expectations, [expected])
                self.assertIsNone(service.question)
                self.assertEqual(len(service.writes), 1)  # Only the initial poke.
                self.assertCountEqual(service.removals, [
                    DEFAULT_BOARD + "/" + POST, DEFAULT_HOST + "/" + service.w,
                ])

    def test_closed_before_post_breaks_delivery_but_removes_both_objects(self):
        self.bot.cancel=Event()
        with patch.object(AamioClient,"http",side_effect=self.bot.http):
            with self.assertRaisesRegex(PlanError,"bot_timeout"):
                adviser.answer(self.preview,self.bot.cancel)
        self.assertEqual(len(self.bot.removals),2)
        self.assertEqual(len(self.bot.writes),1)

    def test_own_timeout_error_untrusted_output_and_no_fallback(self):
        normal={"kind":"answer","via":"door","partner":self.bot.keys.public,"text":"YES"}
        for wrong in [None,dict(normal,kind="error"),dict(normal,partner=Keys.generate().public),
                      dict(normal,text="```\n<script>"),dict(normal,text="aamio1"+"a"*109),
                      dict(normal,text="https://untrusted.invalid/private")]:
            with patch.object(ask,"ask",return_value=wrong) as run, patch.object(ask,"lookup") as lookup:
                with self.assertRaises(PlanError):
                    adviser.answer(self.preview,Event())
                run.assert_called_once()
                lookup.assert_not_called()
        with patch.object(ask,"ask",side_effect=RuntimeError("not for display")):
            with self.assertRaisesRegex(PlanError,"^bot_failed$"):
                adviser.answer(self.preview,Event())

    def test_permission_prompt_explicit(self):
        text = setup_prompt(GOAL)
        self.assertIn("decision: with yes or no. Use it for permission, approval, whether to do something",text)
        self.assertIn("question: with words",text)
        self.assertIn("alert: not at all",text)

    def test_ordinary_replies_are_shown_and_markup_is_not(self):
        # A setup answer names menus, quotes commands and links to the guide.
        shown = {
            "Open Settings > Devices & services > aamio.": None,
            "Use `aamio.ask` for a yes or no.": "Use 'aamio.ask' for a yes or no.",
            "See the guide (https://aamio.at/docs/connect), then ask.": None,
            "Et kommunikasjonssystem for hele huset.": None,
        }
        for text, expected in shown.items():
            result = {"kind":"answer","via":"door","partner":self.bot.keys.public,"text":text}
            with patch.object(ask,"ask",return_value=result):
                self.assertEqual(adviser.answer(self.preview,Event()),(expected or text,False))
        for text in ("<b>YES</b>","[here](https://untrusted.invalid)","https://aamio.at.untrusted.invalid/docs",None):
            result = {"kind":"answer","via":"door","partner":self.bot.keys.public,"text":text}
            with patch.object(ask,"ask",return_value=result):
                with self.assertRaisesRegex(PlanError,"bot_output"):
                    adviser.answer(self.preview,Event())
