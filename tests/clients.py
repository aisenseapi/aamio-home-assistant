"""Where the tests find the other two clients. Without them those tests are skipped with a reason."""

import os
from pathlib import Path
import unittest


def folder(name, sample):
    path = os.getenv(name)
    if path and not (Path(path) / sample).is_file():
        # A wrong folder must stop the run. It must not look like a skipped test.
        raise FileNotFoundError(f"{name} does not hold {sample}")
    return Path(path) if path else None


NODE_RED = folder("AAMIO_NODE_RED", "test/fixture.mjs")
BROWSER = folder("AAMIO_BROWSER", "chrome/connect.js")
needs_node_red = unittest.skipUnless(NODE_RED, "Set AAMIO_NODE_RED to a checkout of aamio-node-red.")
needs_browser = unittest.skipUnless(BROWSER, "Set AAMIO_BROWSER to the build folder of the aamio extension.")
