"""What may leave Home Assistant as text, and what the setup helper tells the model."""

import json
import unittest

from custom_components.aamio.planning import ACTIONS, PlanError, checked, lines, proposal, setup_prompt
from test_pairing import EXAMPLE, PERSON, SEED


class PlanningTests(unittest.TestCase):
    def test_ordinary_long_words_pass(self):
        for text in (
            "Skal ventilasjonsanlegget sl\u00e5s av?",
            "Varmtvannsberederens temperatur er lav. Skal jeg skru den av?",
            "Ist die Feuchtigkeitsmessung in Ordnung?",
        ):
            with self.subTest(text=text):
                self.assertEqual(checked(text), text)

    def test_keys_codes_addresses_and_templates_stop(self):
        for text in (
            EXAMPLE, SEED, PERSON, "Write to abcdefghij2345abcdef.", "The code is " + "ab12" * 8,
            "{{ states('light.private') }}", "Use ${secret}.",
        ):
            with self.subTest(length=len(text)), self.assertRaises(PlanError):
                checked(text)

    def test_long_text_fits_a_block_that_never_wraps_and_keeps_every_word(self):
        text = "The door has been open for ten minutes. " * 6 + "\n\n- Ask first.\n" + "x" * 100
        shown = lines(text)
        self.assertLessEqual(max(len(line) for line in shown.split("\n")), 46)
        self.assertEqual("".join(shown.split()), "".join(text.split()))
        self.assertIn("\n\n- Ask first.\n", shown)
        self.assertEqual(lines("Can the heat go off?"), "Can the heat go off?")

    def test_the_prompt_explains_each_action_and_ends_with_the_goal(self):
        goal = "Sp\u00f8r meg f\u00f8r du lukker \"garasjen\"."
        text = setup_prompt(goal)
        self.assertTrue(text.endswith("\nGoal: " + json.dumps(goal, ensure_ascii=False)))
        for action in ACTIONS:
            self.assertIn("\n" + action + ": ", text)
            self.assertIn("-> " + action + ", ", text)

    def test_a_proposal_has_exactly_an_action_and_a_text(self):
        good = {"action": "decision", "text": "The garage is open. Should I close it?"}
        self.assertEqual({k: proposal(dict(good))[k] for k in good}, good)
        for bad in ({"action": "decision"}, {**good, "contact": "Kim"}, {**good, "action": "unlock"}, {**good, "text": " "}, None, "decision"):
            with self.subTest(bad=bad), self.assertRaises(PlanError):
                proposal(bad)


if __name__ == "__main__":
    unittest.main()
