"""Offline tests for the service code format, including the two actual clients."""

import base64
import hashlib
import json
import subprocess
import unittest

from nacl.signing import SigningKey

from custom_components.aamio.pairing import decode_code, validate_keys
from clients import BROWSER, needs_browser

# A public example. No contact uses it.
SEED = bytes(range(32)).hex()
PERSON = "Kay64UG8yvCyLhqU000LxzYeUm0L_hLIl5S8kyKWbdc"
EXAMPLE = (
    "aamio1aaaqeayeaudaocajbifqydiob4ibceqtcqkrmfyydenbwha5dypstlf24fa3"
    "zsxqwixbvfgtjuf4onq6kjwqx7qszclzjpeteklg3v54ktvek"
)


def _with_peer(public: bytes) -> tuple[str, str]:
    """Make a correctly checksummed test input with a chosen recipient."""
    person = base64.urlsafe_b64encode(public).decode("ascii").rstrip("=")
    body = f"aamio-connect-v1\n{SEED}\n{person}".encode("ascii")
    data = bytes.fromhex(SEED) + public + hashlib.sha256(body).digest()[:4]
    return person, "aamio1" + base64.b32encode(data).decode("ascii").lower().rstrip("=")


class PairingTests(unittest.TestCase):
    def test_reference_example_and_copy_formatting(self):
        for text in (
            EXAMPLE,
            " " + EXAMPLE.upper() + "\n",
            EXAMPLE[:50] + "\r\n  " + EXAMPLE[50:],
        ):
            self.assertEqual(decode_code(text), (SEED, PERSON))
        self.assertEqual(validate_keys(SEED.upper(), PERSON), (SEED, PERSON))

    def test_corrupt_or_incomplete_codes_have_a_fixed_error(self):
        samples = [
            None, 7, "", b"code", "PRACTICE", "aamio1", SEED, PERSON,
            EXAMPLE[6:], EXAMPLE[:-1], EXAMPLE + "a", EXAMPLE.replace("1", "2"),
            EXAMPLE[:-1] + "l",  # Nonzero spare bit, same decoded bytes.
            EXAMPLE.replace("q", "1"), EXAMPLE[:-1] + "\u212a",
        ]
        for index in (6, 20, 57, 80, 110, 113):
            change = "a" if EXAMPLE[index] != "a" else "b"
            samples.append(EXAMPLE[:index] + change + EXAMPLE[index + 1:])
        for text in samples:
            with self.assertRaisesRegex(ValueError, "^invalid_code$"):
                decode_code(text)

    def test_self_and_invalid_public_keys_even_with_valid_checksum(self):
        own = bytes(SigningKey(bytes.fromhex(SEED)).verify_key)
        for public in (own, bytes(32), b"\xff" * 32):
            person, code = _with_peer(public)
            with self.assertRaisesRegex(ValueError, "^invalid_code$"):
                validate_keys(SEED, person)
            with self.assertRaisesRegex(ValueError, "^invalid_code$"):
                decode_code(code)

    def test_reject_noncanonical_and_malformed_manual_fields(self):
        for seed in ("", None, SEED[:-1], SEED + " ", "g" * 64, " " * 64):
            with self.assertRaisesRegex(ValueError, "^invalid_code$"):
                validate_keys(seed, PERSON)
        for person in (None, "", PERSON + "=", PERSON[:-1], PERSON[:-1] + "d",
                       PERSON.replace("_", "/")):
            with self.assertRaisesRegex(ValueError, "^invalid_code$"):
                validate_keys(SEED, person)

    @needs_browser
    def test_codes_from_both_browser_builds(self):
        script = """
            import { makeConnection } from './connect.js';
            import { Keys } from './vendor/aamio.js';
            const pair = makeConnection(Keys.generate().public);
            process.stdout.write(JSON.stringify(pair));
        """
        for browser in ("chrome", "firefox"):
            with self.subTest(browser=browser):
                output = subprocess.run(
                    ["node", "--input-type=module", "-e", script],
                    cwd=BROWSER / browser,
                    capture_output=True,
                    timeout=20,
                    check=True,
                )
                result = json.loads(output.stdout)
                seed, person = decode_code(result["code"])
                # Do not include even temporary identities in failure output.
                self.assertTrue(seed == result["seed"] and person == result["person"])
                key = bytes(SigningKey(bytes.fromhex(seed)).verify_key)
                self.assertTrue(key == base64.urlsafe_b64decode(result["key"] + "="))
