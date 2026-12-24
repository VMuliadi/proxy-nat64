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
unit=
for arg; do case $arg in *.service|*.timer) unit=$arg ;; esac; done
enabled="$(dirname "$STUBLOG")/enabled-$unit"
case " $* " in
*" --user "*) [ -n "$XDG_RUNTIME_DIR" ] || { echo "Failed to connect to user scope bus" >&2; exit 1; } ;;
esac
if [ -n "$STUB_MISSING" ] && [ "$unit" = "$STUB_MISSING" ]; then    # as systemctl for an unknown unit
    case " $* " in
    *" show "*) printf 'LoadState=not-found\\nActiveState=inactive\\n'; exit 0 ;;
    *) echo "Unit $unit does not exist." >&2; exit 1 ;;
    esac
fi
if [ -n "$STUB_FAIL" ]; then
    case " $* " in *" $STUB_FAIL ${STUB_FAIL_UNIT:-ipv6-connect-proxy.service} "*) exit 1 ;; esac
fi
case " $* " in
*"start bad.service "*) exit 1 ;;    # also matches restart
*" restart stuck.service "*) exit 1 ;;
*" show busy.service "*|*" show stuck.service "*) printf 'LoadState=loaded\\nActiveState=reloading\\nEnvironment=%s\\n' "$STUB_ENVIRONMENT" ;;
*" show -p "*) printf 'ActiveState=active\\nUnitFileState=enabled\\n' ;;
*" show "*) printf 'LoadState=loaded\\nActiveState=active\\nEnvironment=%s\\n' "$STUB_ENVIRONMENT" ;;    # systemd_service
*" is-active a.service b.service "*) printf 'active\\ninactive\\n'; exit 3 ;;
*" is-enabled "*) if [ -e "$enabled" ]; then echo enabled; else echo disabled; exit 1; fi ;;
*" enable "*) : > "$enabled" ;;
*" disable "*) rm -f "$enabled" ;;
esac
'''
CURL = '''#!/bin/sh
printf '%s' "${STUB_HTTP:-000}"
'''
PLAYBOOK = str(ROOT / "playbooks/ipv6-proxy.yml")
UNIT = "ipv6-connect-proxy.service"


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
        env = clean_env(**{"HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.tmp),
                           "STUBLOG": str(self.tmp / "calls"),
                           "PATH": f"{self.tmp / 'stub'}:{os.environ['PATH']}", **extra})
        return {name: value for name, value in env.items() if value is not None}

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

    def test_dropin_is_rendered_from_template(self):
        self.conf.write_text('PROXY_SERVICES="foo"\nPROXY_SERVICE_VARS="FOO_PROXY"\n')
        self.ok("on")
        url = "http://127.0.0.1:18118"
        no_proxy = "localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,.local,.lan,.ts.net"
        env = [("HTTPS_PROXY", url), ("https_proxy", url), ("HTTP_PROXY", url),
               ("http_proxy", url), ("NO_PROXY", no_proxy), ("no_proxy", no_proxy),
               ("NODE_USE_ENV_PROXY", "1"), ("FOO_PROXY", url)]
        expected = ("# TEMPORARY: IPv4 WAN outage. Managed by ipv6-proxy (action=off removes it).\n"
                    f"[Unit]\nWants={UNIT}\nAfter={UNIT}\n\n[Service]\n"
                    + "".join(f'Environment="{name}={value}"\n' for name, value in env))
        dropin = self.path(".config/systemd/user/foo.service.d/ipv6-proxy.conf")
        self.assertEqual(dropin.read_text(), expected)

    def test_failing_service_is_reported(self):
        self.conf.write_text('PROXY_SERVICES="bad foo"\n')
        result = self.run_play("on")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not restart bad.service", result.stdout)
        self.assertIn("restarted: foo.service", result.stdout)

    def assert_proxy_failure(self, result, verb):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn(f"could not {verb} {UNIT}", result.stdout)
        self.assertIn("cmd=install", result.stdout)
        self.assertIn(f"journalctl --user -u {UNIT}", result.stdout)
        self.assertNotIn("hunter2secret", output)

    def test_start_without_installed_unit_says_what_to_do(self):
        self.conf.write_text("PROXY_SERVICES=foo\n")
        for action in ("start", "global-on"):
            (self.tmp / "calls").write_text("")
            result = self.run_play(action, STUB_MISSING=UNIT)
            self.assert_proxy_failure(result, "start")
            self.assertNotIn(f"restart {UNIT}", self.calls())
            self.assertNotIn("restart foo.service", self.calls())
            self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())

    def test_failed_proxy_restart_is_explained(self):
        self.conf.write_text("PROXY_SERVICES=foo\n")
        result = self.run_play("start", STUB_FAIL="restart",
                               STUB_ENVIRONMENT="P=hunter2secret")
        self.assert_proxy_failure(result, "restart")
        self.assertNotIn("restart foo.service", self.calls())
        self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())

    def test_failed_proxy_reload_is_explained(self):
        result = self.run_play("block", {"address": "192.168.1.50"}, STUB_FAIL="reload",
                               STUB_ENVIRONMENT="P=hunter2secret")
        self.assert_proxy_failure(result, "reload")
        self.assertNotIn("applied", result.stdout)

    def test_reloading_service_is_really_restarted(self):
        self.conf.write_text('PROXY_SERVICES="busy foo"\n')
        out = self.ok("on", STUB_ENVIRONMENT="P=hunter2secret", ANSIBLE_VERBOSITY="1")
        self.assertIn("systemctl --user restart busy.service", self.calls().splitlines())
        self.assertIn("restarted: busy.service", out)
        self.assertNotIn("hunter2secret", out)
        self.conf.write_text('PROXY_SERVICES="stuck foo"\n')
        result = self.run_play("on")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not restart stuck.service", result.stdout)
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

    def test_on_uses_systemd_service_scope(self):
        self.ok("on")
        calls = self.calls().splitlines()
        self.assertIn(f"systemctl --user show {UNIT}", calls)    # asked by systemd_service
        self.assertEqual([c for c in calls if not c.startswith("systemctl --user ")], [])

    def test_system_mode_uses_system_scope(self):
        extra = {"system": True, "proxy_root": str(self.tmp / "root")}
        self.ok("install", extra)
        self.assertFalse((self.tmp / "calls").exists())    # nothing to reload under proxy_root
        self.ok("on", extra)
        self.assertIn(f"systemctl restart {UNIT}", self.calls().splitlines())
        self.assertNotIn("--user", self.calls())

    def test_start_twice_restarts_each_time(self):
        for _ in range(2):
            self.ok("on")
        calls = self.calls().splitlines()
        self.assertEqual(calls.count(f"systemctl --user restart {UNIT}"), 2)
        reload = calls.index("systemctl --user daemon-reload")
        self.assertLess(reload, calls.index(f"systemctl --user restart {UNIT}"))

    def test_settings_change_reloads_not_restarts(self):
        self.ok("block", {"address": "192.168.1.50"})
        self.assertIn(f"systemctl --user reload {UNIT}", self.calls().splitlines())
        self.assertNotIn(f"restart {UNIT}", self.calls())

    def test_password_stays_out_of_verbose_output(self):
        # systemd_service returns 'systemctl show', with the Environment= of the unit
        self.conf.write_text("PROXY_AUTH=user:hunter2secret\nPROXY_AUTH_EXEMPT=10.9.9.9/32\n"
                             'PROXY_SERVICES="bad foo"\n')
        self.conf.chmod(0o600)
        env = {"ANSIBLE_VERBOSITY": "1", "ANSIBLE_DIFF_ALWAYS": "1",
               "STUB_ENVIRONMENT": "HTTPS_PROXY=http://user:hunter2secret@127.0.0.1:18118"}
        for action, extra in (("on", None), ("block", {"address": "192.168.1.50"}),
                              ("global-on", None), ("off", {"force": True})):
            result = self.run_play(action, extra, **env)
            output = result.stdout + result.stderr
            self.assertNotIn("hunter2secret", output, action)
            if action in ("on", "off"):    # bad.service: still named, still a failure
                self.assertNotEqual(result.returncode, 0, output)
                self.assertIn("could not restart bad.service", output)
                self.assertIn("restarted: foo.service", output)
            else:
                self.assertEqual(result.returncode, 0, output)

    def test_quote_in_service_name_is_refused(self):
        self.conf.write_text('PROXY_SERVICES=a.service "b"\n')
        result = self.run_play("check-config")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PROXY_SERVICES", result.stdout)
        self.assertFalse((self.tmp / "calls").exists())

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

    def test_user_mode_without_runtime_dir(self):
        # systemd_service sets XDG_RUNTIME_DIR when unset; the command tasks must too
        unset = {"XDG_RUNTIME_DIR": None, "DBUS_SESSION_BUS_ADDRESS": None}
        self.ok("install", **unset)
        self.ok("start", **unset)
        self.ok("block", {"address": "192.168.1.50"}, **unset)
        self.assertIn(f"systemctl --user reload {UNIT}", self.calls().splitlines())
        self.assertIn("proxy:   active, enabled", self.ok("status", **unset))
        self.ok("lan-on", {"no_auth": True}, **unset)
        self.ok("stop", {"force": True}, **unset)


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
        for name in ("playbooks", "roles"):
            shutil.copytree(ROOT / name, copy / name)
        for name in ("ipv6-connect-proxy.py", "VERSION"):
            shutil.copy(ROOT / name, copy)
        (copy / "json.py").write_text("raise SystemExit('planted')\n")
        result = subprocess.run(
            ["ansible-playbook", str(copy / "playbooks/ipv6-proxy.yml"), "-e", "cmd=clients"],
            env=self.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")), capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

class Shim(Sandbox):
    """ansible/ipv6-proxy.yml, the old path, run from outside the checkout."""

    def run_shim(self, action):
        # no ANSIBLE_CONFIG: from another directory ansible.cfg is not loaded
        return subprocess.run(
            ["ansible-playbook", str(ROOT / "ansible/ipv6-proxy.yml"), "-e", f"cmd={action}"],
            cwd=self.tmp, env=self.env(), capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=240)

    def test_runs_from_other_directory(self):
        result = self.run_shim("clients")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # -e reached the imported playbook: the default command would have written this
        self.assertFalse(self.path(".config/environment.d/90-ipv6-proxy.conf").exists())
        refused = self.run_shim("nonsense")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("unknown command: nonsense", refused.stdout)

    def test_prints_deprecation(self):
        result = self.run_shim("clients")
        self.assertIn("ansible/ipv6-proxy.yml is deprecated", result.stdout)


if __name__ == "__main__":
    unittest.main()
