"""NAT64 discovery, /health, SOCKS5 and IPv6 clients."""
import asyncio
import json
import shutil
import socket
import subprocess
import time
import unittest
from unittest import mock

from helpers import Proxy, Site, clean_env, load_proxy_module, read_all
from test_proxy import Running, connect_request
from test_robustness import proxy_cli
from test_script import Sandbox

P = load_proxy_module()


def recv_exactly(s, n):
    out = b""
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            break
        out += chunk
    return out


def socks_request(host, port, command=1):
    name = host.encode()
    return bytes((5, command, 0, 3, len(name))) + name + port.to_bytes(2, "big")


class Discovery(unittest.TestCase):
    def run_discovery(self, answers):
        P.configure({"NAT64_PREFIXES": "auto,2001:db8:1::/96"})
        self.addCleanup(P.configure, {})
        self.addCleanup(P._discovered.clear)
        P._discover_next = 0.0

        async def run():
            async def fake_dns(name, *a, **kw):
                self.assertEqual(name, "ipv4only.arpa")
                if answers is None:
                    raise socket.gaierror("no AAAA")
                return [(socket.AF_INET6, 1, 6, "", (ip, 0, 0, 0)) for ip in answers]

            with mock.patch.object(asyncio.get_running_loop(), "getaddrinfo", fake_dns):
                return [str(n) for n in await P.nat64_prefixes()]

        return asyncio.run(run())

    def test_network_prefix_comes_first(self):
        found = self.run_discovery(["2001:db8:64::c000:aa", "2001:db8:64::c000:ab"])
        self.assertEqual(found, ["2001:db8:64::/96", "2001:db8:1::/96"])

    def test_without_dns64_the_list_is_used(self):
        self.assertEqual(self.run_discovery(None), ["2001:db8:1::/96"])


class Nat64Destinations(unittest.TestCase):
    def test_private_ipv4_inside_nat64_is_refused(self):
        P.configure({})
        self.assertTrue(P.blocked("64:ff9b::7f00:1"))
        self.assertTrue(P.blocked("2001:67c:2960:6464::c0a8:1"))
        self.assertFalse(P.blocked("64:ff9b::808:808"))


class Health(Running):
    def test_json(self):
        self.proxy.request(connect_request(f"127.0.0.1:{self.site('http').port}x"))
        reply = self.proxy.request(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
        head, _, body = reply.partition(b"\r\n\r\n")
        self.assertIn(b" 200 ", head)
        data = json.loads(body)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["open_connections"], 0)
        self.assertEqual(data["connections"]["total"], 1)


class Socks(Running):
    def open(self, host, port, **kw):
        s = self.proxy.connect()
        self.addCleanup(s.close)
        s.sendall(b"\x05\x01\x00")
        self.assertEqual(recv_exactly(s, 2), b"\x05\x00")
        s.sendall(socks_request(host, port, **kw))
        return s, recv_exactly(s, 10)

    def test_tunnel(self):
        s, reply = self.open("127.0.0.1", self.site().port)
        self.assertEqual(reply[1], 0)
        s.sendall(b"hello")
        self.assertEqual(recv_exactly(s, 5), b"hello")

    def test_udp_not_supported(self):
        self.assertEqual(self.open("127.0.0.1", 53, command=3)[1][1], 7)

    def test_nothing_listening(self):
        self.assertEqual(self.open("127.0.0.1", 1)[1][1], 5)

    @unittest.skipUnless(shutil.which("curl"), "curl not installed")
    def test_with_curl(self):
        url = f"http://127.0.0.1:{self.site('http').port}/"
        out = subprocess.run(
            ["curl", "-sS", "-m", "10", "--noproxy", "",
             "--socks5-hostname", f"127.0.0.1:{self.proxy.port}", url],
            env=clean_env(), capture_output=True, check=False)
        self.assertEqual(out.stdout, b"ok", out.stderr)


class SocksRules(Running):
    settings = {"ALLOWED_DESTINATIONS": "", "ALLOWED_PORTS": "443"}

    def test_same_destination_and_port_rules(self):
        for host, port in (("192.168.0.1", 443), ("example.com", 25)):
            with self.subTest(host=host, port=port):
                reply = self.proxy.request(b"\x05\x01\x00" + socks_request(host, port))
                self.assertEqual(reply[:4], b"\x05\x00\x05\x02")


class SocksAuth(Running):
    settings = {"PROXY_AUTH": "alice:s3cret", "PROXY_AUTH_EXEMPT": ""}

    def auth(self, password):
        pw = password.encode()
        return b"\x05\x01\x02\x01\x05alice" + bytes((len(pw),)) + pw

    def test_password_required(self):
        self.assertEqual(self.proxy.request(b"\x05\x01\x00"), b"\x05\xff")
        self.assertEqual(self.proxy.request(self.auth("wrong")), b"\x05\x02\x01\x01")
        with self.proxy.connect() as s:
            s.sendall(self.auth("s3cret"))
            self.assertEqual(recv_exactly(s, 4), b"\x05\x02\x01\x00")
            s.sendall(socks_request("127.0.0.1", self.site().port))
            self.assertEqual(recv_exactly(s, 10)[1], 0)
        time.sleep(0.3)
        self.assertIn("user=alice", self.proxy.log())


def has_ipv6_loopback():
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


@unittest.skipUnless(has_ipv6_loopback(), "no IPv6 loopback")
class IPv6Clients(unittest.TestCase):
    def proxy(self, clients):
        proxy = Proxy(PROXY_BIND6="::1", ALLOWED_CLIENTS=clients)
        self.addCleanup(proxy.stop)
        return proxy

    def test_listed_client_connects(self):
        site = Site("http")
        self.addCleanup(site.stop)
        proxy = self.proxy("127.0.0.0/8,::1/128")
        with proxy.connect("::1", socket.AF_INET6) as s:
            s.sendall(f"GET http://127.0.0.1:{site.port}/ HTTP/1.1\r\n\r\n".encode())
            self.assertTrue(read_all(s).endswith(b"ok"))

    def test_other_address_refused(self):
        proxy = self.proxy("127.0.0.0/8,fd00::/8")
        with proxy.connect("::1", socket.AF_INET6) as s:
            self.assertEqual(s.recv(10), b"")

    def test_needs_an_ipv6_client_network(self):
        result = proxy_cli("--check-config", PROXY_BIND6="::")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ALLOWED_CLIENTS", result.stderr)


class LanOff6(Sandbox):
    def test_lan_off_closes_ipv6_too(self):
        self.conf.write_text("PROXY_BIND6=::\nALLOWED_CLIENTS=fd00::/8\n")
        self.ok("lan-off")
        self.assertIn("PROXY_BIND6=\n", self.conf.read_text())


if __name__ == "__main__":
    unittest.main()
