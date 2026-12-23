"""The documented files stay usable."""
import re
import unittest

from helpers import ROOT
from test_script import Sandbox


class Units(unittest.TestCase):
    def test_install_guide_shows_the_units_as_shipped(self):
        guide = (ROOT / "INSTALL.md").read_text()
        for unit in sorted((ROOT / "systemd").rglob("*.*")):
            if unit.parent.name == "system" and unit.suffix == ".timer":
                continue
            name = unit.relative_to(ROOT).as_posix()
            with self.subTest(unit=name):
                self.assertIn(f"#### `{name}`\n\n```ini\n{unit.read_text()}```\n", guide)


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
