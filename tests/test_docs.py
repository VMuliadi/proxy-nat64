"""The documented files stay usable."""
import re
import unittest

from helpers import ROOT
from test_script import Sandbox


class Example(Sandbox):
    def test_every_documented_default_is_valid(self):
        text = (ROOT / "ipv6-proxy.conf.example").read_text()
        self.conf.write_text(re.sub(r"(?m)^#(?=[A-Z0-9_]+=)", "", text))
        self.conf.chmod(0o600)
        result = self.run_script("check-config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unknown setting", result.stderr)


if __name__ == "__main__":
    unittest.main()
