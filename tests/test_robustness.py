"""Bad input, bad settings, shutdown, help and version."""
import signal
import subprocess
import sys
import time
import unittest

from helpers import PROXY, ROOT, Proxy, Site, clean_env, read_head
from test_proxy import Running, connect_request
from test_script import Sandbox

VERSION = (ROOT / "VERSION").read_text().strip()


def proxy_cli(*args, **env):
    return subprocess.run([sys.executable, str(PROXY), *args], env=clean_env(**env),
                          capture_output=True, text=True, timeout=30, check=False)


class BadTargets(Running):
    def test_400_without_python_error(self):
        for target in ("example.com", "example.com:abc", "example.com:0", "example.com:70000",
                       ":443", "[::1]", "a:b:443"):
            with self.subTest(target=target):
                self.assertIn(b" 400 ", self.proxy.request(connect_request(target)))
        self.assertNotIn("Error", self.proxy.log())


class Shutdown(unittest.TestCase):
    def start(self, grace):
        proxy, site = Proxy(SHUTDOWN_GRACE=grace), Site()
        self.addCleanup(proxy.stop)
        self.addCleanup(site.stop)
        s = proxy.connect()
        self.addCleanup(s.close)
        s.sendall(connect_request(f"127.0.0.1:{site.port}"))
        self.assertIn(b" 200 ", read_head(s))
        proxy.proc.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 5
        while "stopping" not in proxy.log() and time.monotonic() < deadline:
            time.sleep(0.05)
        return proxy, s

    def test_open_tunnel_keeps_working_then_proxy_exits(self):
        proxy, s = self.start("10")
        with self.assertRaises(OSError):
            proxy.connect()
        s.sendall(b"still")
        self.assertEqual(s.recv(5), b"still")
        s.close()
        self.assertEqual(proxy.proc.wait(5), 0)

    def test_grace_limit(self):
        proxy, s = self.start("0.5")
        self.assertEqual(proxy.proc.wait(10), 0)
        self.assertEqual(s.recv(10), b"")
        self.assertIn(" stopped", proxy.log())
        self.assertNotIn("Traceback", proxy.log())


class Settings(unittest.TestCase):
    def test_defaults_are_valid(self):
        self.assertEqual(proxy_cli("--check-config").returncode, 0)

    def test_each_bad_value_is_named(self):
        bad = {"PROXY_PORT": "80a", "PROXY_BIND": "::1", "V4_TIMEOUT": "x",
               "ALLOWED_CLIENTS": "10.0.0.1/8", "NAT64_PREFIXES": "2001:db8::/64"}
        for name, value in bad.items():
            with self.subTest(name=name):
                result = proxy_cli("--check-config", **{name: value})
                self.assertEqual(result.returncode, 1)
                self.assertTrue(result.stderr.startswith(name + ":"), result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_version_and_help(self):
        self.assertEqual(proxy_cli("--version").stdout.strip(), VERSION)
        self.assertIn("--check-config", proxy_cli("--help").stdout)


class ScriptSettings(Sandbox):
    def test_version_and_help(self):
        self.assertEqual(self.ok("--version").strip(), VERSION)
        self.assertIn("check-config", self.ok("--help"))
        self.assertEqual(self.run_script("nonsense").returncode, 2)

    def test_bad_values_stop_on(self):
        self.conf.write_text('PROXY_PORT=abc\nWATCH_NEEDED=0\nPROXY_SERVICES="a/b"\n')
        result = self.run_script("on")
        self.assertEqual(result.returncode, 1)
        for name in ("PROXY_PORT", "WATCH_NEEDED", "PROXY_SERVICES"):
            self.assertIn(name + ":", result.stderr)
        self.assertFalse((self.tmp / "calls").exists())

    def test_off_still_works_with_bad_settings(self):
        self.conf.write_text("WATCH_NEEDED=zero\n")
        self.ok("off", "--force")

    def test_file_is_never_executed(self):
        marker = self.tmp / "ran"
        self.conf.write_text(f"NO_PROXY_LIST=$(touch {marker})\nPATH=/nowhere\n")
        result = self.run_script("check-config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("unknown setting PATH", result.stderr)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
