"""Control script tests: throwaway HOME, systemctl and journalctl replaced by stubs."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT, clean_env

SYSTEMCTL = '''#!/bin/sh
echo "systemctl $*" >> "$STUBLOG"
case "$*" in *"restart bad.service"*) exit 1 ;; esac
'''
CURL = '''#!/bin/sh
printf 000
'''
JOURNALCTL = '''#!/bin/sh
[ -z "${STUB_JOURNAL:-}" ] || cat "$STUB_JOURNAL"
'''


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        (self.home / ".config").mkdir(parents=True)
        (self.tmp / "stub").mkdir()
        for name, body in (("systemctl", SYSTEMCTL), ("journalctl", JOURNALCTL), ("curl", CURL)):
            path = self.tmp / "stub" / name
            path.write_text(body)
            path.chmod(0o755)
        self.conf = self.home / ".config/ipv6-proxy.conf"

    def env(self, **extra):
        return clean_env(HOME=str(self.home), XDG_RUNTIME_DIR=str(self.tmp),
                         STUBLOG=str(self.tmp / "calls"),
                         PATH=f"{self.tmp / 'stub'}:{os.environ['PATH']}", **extra)

    def run_script(self, *args, **env):
        return subprocess.run([str(ROOT / "ipv6-proxy"), *args], env=self.env(**env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=60)

    def ok(self, *args, **env):
        result = self.run_script(*args, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def path(self, relative):
        return self.home / relative

    def calls(self):
        return (self.tmp / "calls").read_text()


class OnOff(Sandbox):
    def test_on_without_services(self):
        self.ok("on")
        self.assertIn("HTTPS_PROXY=http://127.0.0.1:18118",
                      self.path(".config/environment.d/90-ipv6-proxy.conf").read_text())

    def test_off_refuses_while_ipv4_down(self):
        self.ok("on")
        self.assertEqual(self.run_script("off", WATCH_FAKE_V4="down").returncode, 1)
        self.ok("off", "--force")
        self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())

    def test_routes_services(self):
        self.conf.write_text('PROXY_SERVICES="foo"\nPROXY_SERVICE_VARS="FOO_PROXY"\n')
        self.ok("on")
        dropin = self.path(".config/systemd/user/foo.service.d/ipv6-proxy.conf")
        self.assertIn('Environment="FOO_PROXY=http://127.0.0.1:18118"', dropin.read_text())
        self.ok("off", "--force")
        self.assertFalse(dropin.exists())

    def test_failing_service_is_reported(self):
        self.conf.write_text('PROXY_SERVICES="bad foo"\n')
        result = self.run_script("on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not restart bad.service", result.stderr)
        self.assertIn("restarted: foo.service", result.stdout)


class Lan(Sandbox):
    def test_switching_keeps_other_settings(self):
        self.conf.write_text("PROXY_PORT=19000\n")
        self.ok("lan-on")
        self.assertIn("PROXY_BIND=0.0.0.0", self.conf.read_text())
        self.ok("lan-off")
        self.assertEqual(self.conf.read_text(), "PROXY_PORT=19000\nPROXY_BIND=127.0.0.1\n")


class Watch(Sandbox):
    def watch(self, lan):
        return self.ok("watch", WATCH_FAKE_V4="up", WATCH_FAKE_LAN=lan)

    def test_reverts_after_three_checks(self):
        self.ok("on")
        for _ in range(3):
            self.watch("no")
        self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())
        self.assertFalse(self.path(".config/ipv6-proxy.draining").exists())
        self.assertIn("auto-revert exit code: 0",
                      self.path(".local/state/ipv6-proxy/revert.log").read_text())

    def test_drains_for_lan_clients(self):
        self.ok("on")
        for _ in range(3):
            self.watch("yes")
        flag = self.path(".config/ipv6-proxy.draining")
        self.assertTrue(flag.exists())
        self.assertIn("draining", self.watch("yes"))
        self.watch("no")
        self.assertFalse(flag.exists())

    def test_lan_detection_reads_the_log(self):
        self.ok("on")
        journal = self.tmp / "journal"
        journal.write_text("192.168.1.9 a:443 v6 tx=1 rx=1 0.1s ok\n")
        for _ in range(3):
            self.ok("watch", WATCH_FAKE_V4="up", STUB_JOURNAL=str(journal))
        self.assertTrue(self.path(".config/ipv6-proxy.draining").exists())


if __name__ == "__main__":
    unittest.main()
