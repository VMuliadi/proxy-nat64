"""Playbook tests: throwaway HOME, systemctl and curl replaced by stubs."""
import json
import os
import subprocess
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT, clean_env

SYSTEMCTL = '''#!/bin/sh
echo "systemctl $*" >> "$STUBLOG"
case "$*" in
*"restart bad.service"*) exit 1 ;;
*"show -p"*) printf 'ActiveState=active\\nUnitFileState=enabled\\n' ;;
*"is-active a.service b.service"*) printf 'active\\ninactive\\n'; exit 3 ;;
esac
'''
CURL = '''#!/bin/sh
printf '%s' "${STUB_HTTP:-000}"
'''
PLAYBOOK = str(ROOT / "ansible/ipv6-proxy.yml")


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@unittest.skipIf(os.environ.get("SKIP_PLAYBOOK"), "SKIP_PLAYBOOK is set")
class Sandbox(unittest.TestCase):
    """Base of every test that runs the playbook. conftest.py selects by this class."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        (self.home / ".config").mkdir(parents=True)
        (self.tmp / "stub").mkdir()
        for name, body in (("systemctl", SYSTEMCTL), ("curl", CURL)):
            path = self.tmp / "stub" / name
            path.write_text(body)
            path.chmod(0o755)
        self.conf = self.home / ".config/ipv6-proxy.conf"

    def env(self, **extra):
        return clean_env(HOME=str(self.home), XDG_RUNTIME_DIR=str(self.tmp),
                         STUBLOG=str(self.tmp / "calls"),
                         PATH=f"{self.tmp / 'stub'}:{os.environ['PATH']}", **extra)

    def run_play(self, action, extra=None, **env):
        """Run one action. `extra` holds further extra variables."""
        variables = {"cmd": action, **(extra or {})}
        return subprocess.run(["ansible-playbook", PLAYBOOK, "-e", json.dumps(variables)],
                              env=self.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"), **env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=240)

    def ok(self, action, extra=None, **env):
        result = self.run_play(action, extra, **env)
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
        self.assertIn("IPv4 still down", self.run_play("off").stdout)
        self.ok("off", {"force": True})
        self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())

    def test_routes_services(self):
        self.conf.write_text('PROXY_SERVICES="foo"\nPROXY_SERVICE_VARS="FOO_PROXY"\n')
        self.ok("on")
        dropin = self.path(".config/systemd/user/foo.service.d/ipv6-proxy.conf")
        self.assertIn('Environment="FOO_PROXY=http://127.0.0.1:18118"', dropin.read_text())
        self.ok("off", {"force": True})
        self.assertFalse(dropin.exists())

    def test_failing_service_is_reported(self):
        self.conf.write_text('PROXY_SERVICES="bad foo"\n')
        result = self.run_play("on")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not restart bad.service", result.stdout)
        self.assertIn("restarted: foo.service", result.stdout)

    def test_dropped_service_loses_its_dropin(self):
        self.conf.write_text("PROXY_SERVICES=a b\n")
        self.ok("on")
        units = self.path(".config/systemd/user")
        for name in ("a", "b"):
            (units / f"{name}.service.d/own.conf").write_text("")
        out = self.ok("status")
        self.assertIn("proxy:   active, enabled", out)
        self.assertIn("a.service active, uses proxy", out)
        self.assertIn("b.service inactive, uses proxy", out)
        self.conf.write_text("PROXY_SERVICES=b\n")
        (self.tmp / "calls").write_text("")
        self.ok("on")
        self.assertFalse((units / "a.service.d/ipv6-proxy.conf").exists())
        self.assertTrue((units / "b.service.d/ipv6-proxy.conf").exists())
        for name in ("a", "b"):
            self.assertTrue((units / f"{name}.service.d/own.conf").exists())
            self.assertIn(f"restart {name}.service", self.calls())

    def test_new_files_and_folders_are_private(self):
        self.conf.write_text("PROXY_SERVICES=foo\n")
        self.ok("on")
        for folder, name in ((".config/environment.d", "90-ipv6-proxy.conf"),
                             (".config/systemd/user/foo.service.d", "ipv6-proxy.conf")):
            self.assertEqual(mode(self.path(folder)), 0o700)
            self.assertEqual(mode(self.path(folder) / name), 0o600)
        self.assertEqual(mode(self.path(".config/ipv6-proxy.env")), 0o600)

    def test_quote_in_no_proxy_list_is_refused(self):
        self.conf.write_text('PROXY_SERVICES=foo\nNO_PROXY_LIST=x" "LD_PRELOAD=/tmp/x.so\n')
        result = self.run_play("on")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NO_PROXY_LIST", result.stdout)
        self.assertFalse(self.path(".config/systemd/user/foo.service.d").exists())
        self.conf.write_text("NO_PROXY_LIST=[::1],*.lan,10.0.0.0/8\n")
        self.ok("check-config")

    def test_off_runs_once_ipv4_is_back(self):
        self.ok("on")
        self.ok("off", STUB_HTTP="200")
        self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())


class Lifecycle(Sandbox):
    def test_install_start_stop_uninstall(self):
        self.ok("install")
        program = self.path(".local/bin/ipv6-connect-proxy.py")
        unit = self.path(".config/systemd/user/ipv6-connect-proxy.service")
        self.assertTrue(program.exists())
        self.assertTrue(unit.exists())
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o600)
        self.ok("start")
        env = self.path(".config/environment.d/90-ipv6-proxy.conf")
        self.assertTrue(env.exists())
        self.ok("stop", {"force": True})
        self.assertFalse(env.exists())
        self.conf.write_text("PROXY_PORT=19000\n")
        self.ok("start")
        self.ok("uninstall", {"force": False})     # IPv4 is down here
        self.assertFalse(env.exists())
        self.assertFalse(program.exists())
        self.assertFalse(unit.exists())
        self.assertEqual(self.conf.read_text(), "PROXY_PORT=19000\n")


class Lan(Sandbox):
    def test_switching_keeps_other_settings(self):
        self.conf.write_text("PROXY_PORT=19000\n")
        refused = self.run_play("lan-on")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("no_auth=true", refused.stdout)
        self.assertEqual(self.conf.read_text(), "PROXY_PORT=19000\n")
        self.ok("lan-on", {"no_auth": True})
        self.assertIn("PROXY_BIND=0.0.0.0", self.conf.read_text())
        self.ok("lan-off")
        self.assertEqual(self.conf.read_text(), "PROXY_PORT=19000\nPROXY_BIND=127.0.0.1\n")

    def test_password_is_enough_and_link_and_mode_are_kept(self):
        target = self.home / "real.conf"
        target.write_text("PROXY_AUTH=alice:s3cret\n")
        target.chmod(0o400 | 0o200)
        self.conf.symlink_to(target)
        self.ok("lan-on")
        self.assertTrue(self.conf.is_symlink())
        self.assertIn("PROXY_BIND=0.0.0.0", target.read_text())
        target.write_text("")
        target.chmod(0o640)
        self.ok("lan-off")
        self.assertEqual(mode(target), 0o640)

    def test_new_settings_file_is_private(self):
        self.ok("lan-off")
        self.assertEqual(mode(self.conf), 0o600)


class Isolated(Sandbox):
    def test_nothing_is_imported_from_the_checkout(self):
        copy = self.tmp / "checkout"
        copy.mkdir()
        shutil.copytree(ROOT / "ansible", copy / "ansible")
        for name in ("ipv6-connect-proxy.py", "VERSION"):
            shutil.copy(ROOT / name, copy)
        (copy / "json.py").write_text("raise SystemExit('planted')\n")
        result = subprocess.run(
            ["ansible-playbook", str(copy / "ansible/ipv6-proxy.yml"), "-e", "cmd=clients"],
            env=self.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")), capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
