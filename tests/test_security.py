"""Ports, limits, idle timeout and authentication."""
import base64
import stat
import time
import unittest

from helpers import Proxy, read_head
from test_proxy import Running, connect_request
from test_robustness import proxy_cli
from test_script import Sandbox


def login(target, user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return (f"CONNECT {target} HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {token}\r\n\r\n").encode()


class DefaultPorts(Running):
    settings = {"ALLOWED_PORTS": ""}

    def test_only_web_ports(self):
        for target in ("127.0.0.1:25", "127.0.0.1:22", "127.0.0.1:8080"):
            with self.subTest(target=target):
                self.assertIn(b" 403 ", self.proxy.request(connect_request(target)))
        reply = self.proxy.request(b"GET http://127.0.0.1:25/ HTTP/1.1\r\n\r\n")
        self.assertIn(b" 403 ", reply)


class PortRanges(unittest.TestCase):
    def test_list_and_range(self):
        site_free = Proxy(ALLOWED_PORTS="443, 20000-20010")
        self.addCleanup(site_free.stop)
        self.assertIn(b" 403 ", site_free.request(connect_request("127.0.0.1:19999")))
        self.assertIn(b" 502 ", site_free.request(connect_request("127.0.0.1:20005")))

    def test_bad_values(self):
        for value in ("0", "70000", "90-80", "http"):
            with self.subTest(value=value):
                self.assertEqual(proxy_cli("--check-config", ALLOWED_PORTS=value).returncode, 1)


class PerClient(Running):
    settings = {"MAX_PER_CLIENT": "1"}

    def test_second_connection_refused_until_first_ends(self):
        port = self.site().port
        first, head = self.tunnel(f"127.0.0.1:{port}")
        self.assertIn(b" 200 ", head)
        self.assertIn(b" 503 ", self.tunnel(f"127.0.0.1:{port}")[1])
        first.close()
        time.sleep(0.5)
        self.assertIn(b" 200 ", self.tunnel(f"127.0.0.1:{port}")[1])


class Total(PerClient):
    settings = {"MAX_CONNECTIONS": "1", "MAX_PER_CLIENT": "0"}


class Idle(Running):
    settings = {"IDLE_TIMEOUT": "1"}

    def test_silent_tunnel_closed_and_busy_one_kept(self):
        s, _ = self.tunnel(f"127.0.0.1:{self.site().port}")
        for _ in range(5):
            time.sleep(0.4)
            s.sendall(b"x")
            self.assertEqual(s.recv(1), b"x")
        started = time.monotonic()
        try:
            self.assertEqual(s.recv(1), b"")
        except ConnectionResetError:
            pass
        self.assertLess(time.monotonic() - started, 4)
        time.sleep(0.2)
        self.assertIn(" idle", self.proxy.log())


class Auth(Running):
    # 127.0.0.2 stands for the local host, 127.0.0.1 for a LAN client
    settings = {"PROXY_AUTH": "alice:s3cret,bob:p@ss:word", "PROXY_AUTH_EXEMPT": "127.0.0.2/32"}

    def test_lan_client_needs_valid_credentials(self):
        target = f"127.0.0.1:{self.site().port}"
        for request in (connect_request(target), login(target, "alice", "wrong"),
                        login(target, "nobody", "s3cret")):
            reply = self.proxy.request(request)
            self.assertIn(b" 407 ", reply)
            self.assertIn(b"Proxy-Authenticate: Basic", reply)
        for user, password in (("alice", "s3cret"), ("bob", "p@ss:word")):
            with self.proxy.connect() as s:
                s.sendall(login(target, user, password))
                self.assertIn(b" 200 ", read_head(s))
        time.sleep(0.3)
        log = self.proxy.log()
        self.assertIn("user=alice", log)
        self.assertNotIn("s3cret", log)

    def test_local_client_is_exempt(self):
        site = self.site()
        import socket
        with socket.socket() as s:
            s.settimeout(10)
            s.bind(("127.0.0.2", 0))
            s.connect(("127.0.0.1", self.proxy.port))
            s.sendall(connect_request(f"127.0.0.1:{site.port}"))
            self.assertIn(b" 200 ", read_head(s))


class AuthSettings(unittest.TestCase):
    def test_errors_do_not_print_passwords(self):
        result = proxy_cli("--check-config", PROXY_AUTH="alice:top secret")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("secret", result.stderr)

    def test_url(self):
        self.assertEqual(proxy_cli("--local-proxy-url", PROXY_AUTH="a:b").stdout,
                         "http://127.0.0.1:18118\n")
        self.assertEqual(proxy_cli("--local-proxy-url", PROXY_AUTH="a:p@%",
                                   PROXY_AUTH_EXEMPT="").stdout,
                         "http://a:p%40%25@127.0.0.1:18118\n")


class ScriptAuth(Sandbox):
    def write_conf(self, mode=0o600, exempt_line=""):
        self.conf.write_text('PROXY_AUTH=alice:pa$$%word\nPROXY_SERVICES="foo"\n' + exempt_line)
        self.conf.chmod(mode)

    def test_refuses_readable_settings_file(self):
        self.write_conf(0o644)
        result = self.run_play("on")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("chmod 600", result.stdout)

    def test_exempt_host_gets_no_password(self):
        self.write_conf()
        self.ok("on")
        for name in (".config/environment.d/90-ipv6-proxy.conf",
                     ".config/systemd/user/foo.service.d/ipv6-proxy.conf"):
            self.assertNotIn("alice", self.path(name).read_text())

    def test_password_is_escaped_private_and_not_shown(self):
        self.write_conf(exempt_line="PROXY_AUTH_EXEMPT=\n")
        out = self.ok("on") + self.ok("status")
        self.assertNotIn("alice", out)
        dropin = self.path(".config/systemd/user/foo.service.d/ipv6-proxy.conf")
        self.assertIn("alice:pa%%24%%24%%25word@", dropin.read_text())
        for name in (dropin, self.path(".config/environment.d/90-ipv6-proxy.conf"),
                     self.path(".config/ipv6-proxy.env")):
            self.assertEqual(stat.S_IMODE(name.stat().st_mode), 0o600, name)
        self.assertNotIn("alice", self.calls())


if __name__ == "__main__":
    unittest.main()
