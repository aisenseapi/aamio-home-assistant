"""Check the sample automation without connecting a device."""

from pathlib import Path
import unittest

import jinja2
import yaml


BASE = Path(__file__).resolve().parents[1]


class BlueprintLoader(yaml.SafeLoader):
    pass


BlueprintLoader.add_constructor("!input", lambda loader, node: loader.construct_scalar(node))


class Samples(unittest.TestCase):
    def setUp(self):
        file = BASE / "blueprints/automation/aamio/ask_on_event.yaml"
        self.flow = yaml.load(file.read_text(encoding="utf-8"), Loader=BlueprintLoader)

    def test_only_the_question_leaves_home_assistant(self):
        self.assertEqual(self.flow["mode"], "single")
        self.assertEqual(self.flow["triggers"], [
            {"trigger":"state","entity_id":"sensor","from":"off","to":"on"}
        ])
        ask, notification = self.flow["actions"]
        self.assertEqual(ask["action"], "aamio.ask")
        self.assertEqual(ask["data"], {"contact":"contact", "kind":"decision", "text":"question", "seconds":"seconds"})
        self.assertEqual(ask["response_variable"], "answer")
        self.assertEqual(notification["action"], "persistent_notification.create")

    def test_all_outcomes_are_informational(self):
        message = self.flow["actions"][-1]["data"]["message"]
        template = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(message)
        for status, approved, phrase in [
            ("yes",True,"answered yes"),("yes",False,"No confirmed answer"),
            ("no",False,"answered no"),("timeout",False,"Time expired"),
            ("answered",False,"No confirmed answer"),
        ]:
            shown = template.render(answer={"status":status,"approved":approved,"cleanup":"unconfirmed"})
            self.assertIn(phrase, shown)
            self.assertIn("No device action", shown)
            self.assertIn("not confirmed", shown)
        self.assertIn("No confirmed answer", template.render())
        self.assertIn("No confirmed answer", template.render(answer=None))

    def test_team_script_requires_new_targets(self):
        sample = yaml.safe_load((BASE/"examples/review.yaml").read_text(encoding="utf8"))
        review, stop = sample["sequence"]
        self.assertEqual(review["action"], "aamio.team")
        for field in ("writer","reviewer"):
            self.assertTrue(review["data"][field].startswith("REPLACE_WITH_"))
        self.assertEqual(stop["response_variable"],review["response_variable"])
