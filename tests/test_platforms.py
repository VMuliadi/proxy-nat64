"""System-wide mode (under a test root) and the files for other platforms."""
import os
import plistlib
import subprocess
import unittest
from unittest import mock

from helpers import ROOT, load_proxy_module
from test_script import Sandbox


class SystemMode(Sandbox):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "root"
        (self.root / "etc").mkdir(parents=True)
        self.conf = self.root / "etc/ipv6-proxy.conf"

    def system(self, action, extra=None):
        return self.run_play(action, {"system": True, "proxy_root": str(self.root), **(extra or {})})

    def test_on_and_off_use_system_units(self):
        self.conf.write_text("PROXY_SERVICES=foo\n")
        result = self.system("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        dropin = self.root / "etc/systemd/system/foo.service.d/ipv6-proxy.conf"
        profile = self.root / "etc/profile.d/ipv6-proxy.sh"
        self.assertTrue(dropin.exists())
        self.assertIn("export HTTPS_PROXY='http://127.0.0.1:18118'", profile.read_text())
        self.assertEqual(profile.stat().st_mode & 0o777, 0o644)
        self.assertNotIn("--user", self.calls())
        self.assertEqual(self.system("off", {"force": True}).returncode, 0)
        self.assertFalse(dropin.exists())
        self.assertFalse(profile.exists())
        self.assertFalse((self.home / ".config/environment.d").exists())

    def test_refuses_a_password_for_local_programs(self):
        self.conf.write_text("PROXY_AUTH=a:b\nPROXY_AUTH_EXEMPT=\n")
        self.conf.chmod(0o600)
        result = self.system("on")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PROXY_AUTH_EXEMPT", result.stdout)

    def test_bad_root_folder_is_refused(self):
        for variables in ({"system": True, "proxy_root": "/"},
                          {"system": True, "proxy_root": "relative"},
                          {"proxy_root": str(self.root)}):
            with self.subTest(variables=variables):
                result = self.run_play("clients", variables)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("proxy_root", result.stdout)

    @unittest.skipIf(os.geteuid() == 0, "running as root")
    def test_needs_root(self):
        result = self.run_play("status", {"system": True})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be run as root", result.stdout)


class SystemInstall(Sandbox):
    def test_make_install_system_into_destdir(self):
        dest = self.tmp / "dest"
        (dest / "etc").mkdir(parents=True)
        for target in ("install-system", "uninstall-system"):
            result = subprocess.run(["make", target, f"DESTDIR={dest}"], cwd=ROOT,
                                    env=self.env(), capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((dest / "usr/local/bin/ipv6-connect-proxy.py").exists(),
                             target == "install-system")
        self.assertTrue((dest / "etc/ipv6-proxy.conf").exists())


class OtherPlatforms(unittest.TestCase):
    def test_plist_parses(self):
        with open(ROOT / "contrib/macos/local.ipv6-proxy.plist", "rb") as f:
            self.assertIn("ProgramArguments", plistlib.load(f))

    def test_keepalive_without_linux_socket_options(self):
        proxy = load_proxy_module()

        class Sock:
            def setsockopt(self, *a):
                pass

        class Writer:
            def get_extra_info(self, name):
                return Sock()

        with mock.patch.object(proxy.socket, "TCP_KEEPIDLE", create=True) as _:
            del proxy.socket.TCP_KEEPIDLE
            proxy.keepalive(Writer())


if __name__ == "__main__":
    unittest.main()
