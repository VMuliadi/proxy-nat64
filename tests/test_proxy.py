"""Proxy tests. No internet access needed."""
import asyncio
import socket
import unittest
from unittest import mock

from helpers import Proxy, Site, load_proxy_module, read_head

P = load_proxy_module()


def connect_request(target):
    return f"CONNECT {target} HTTP/1.1\r\n\r\n".encode()


class Running(unittest.TestCase):
    settings = {}

    def setUp(self):
        self.proxy = Proxy(**self.settings)
        self.addCleanup(self.proxy.stop)

    def site(self, kind="echo"):
        site = Site(kind)
        self.addCleanup(site.stop)
        return site

    def tunnel(self, target, **kw):
        s = self.proxy.connect(**kw)
        self.addCleanup(s.close)
        s.sendall(connect_request(target))
        return s, read_head(s)


class Traffic(Running):
    def test_tunnel(self):
        s, head = self.tunnel(f"127.0.0.1:{self.site().port}")
        self.assertIn(b" 200 ", head)
        s.sendall(b"hello")
        self.assertEqual(s.recv(5), b"hello")

    def test_plain_http_headers_rewritten(self):
        site = self.site("http")
        reply = self.proxy.request(
            f"GET http://127.0.0.1:{site.port}/a?b=1 HTTP/1.1\r\n"
            "Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic eDp5\r\n"
            "Connection: X-Hop\r\nX-Hop: 1\r\nX-Keep: 2\r\n\r\n".encode())
        self.assertTrue(reply.endswith(b"ok"))
        head = site.heads[0]
        self.assertTrue(head.startswith(b"GET /a?b=1 HTTP/1.1\r\n"))
        self.assertIn(b"X-Keep: 2", head)
        self.assertIn(b"Host: 127.0.0.1:", head)
        self.assertIn(b"Connection: close", head)
        for gone in (b"Proxy-", b"X-Hop: 1"):
            self.assertNotIn(gone, head)

    def test_origin_form_is_rejected(self):
        self.assertIn(b" 400 ", self.proxy.request(b"GET /x HTTP/1.1\r\nHost: a\r\n\r\n"))


class RefusedDestination(Running):
    settings = {"ALLOWED_DESTINATIONS": ""}

    def test_private_and_local(self):
        for target in ("127.0.0.1:80", "192.168.0.1:443", "100.64.0.1:80", "[::1]:80",
                       "[::ffff:127.0.0.1]:80"):
            with self.subTest(target=target):
                self.assertIn(b" 403 ", self.proxy.request(connect_request(target)))


class RefusedClient(Running):
    settings = {"ALLOWED_CLIENTS": "10.0.0.0/8"}

    def test_closed_without_reply(self):
        with self.proxy.connect() as s:
            self.assertEqual(s.recv(100), b"")
        self.assertIn("rejected client", self.proxy.log())


class Units(unittest.TestCase):
    def test_nat64_address(self):
        prefix = P.ipaddress.ip_network("2001:67c:2960:6464::/96")
        self.assertEqual(P.nat64_addr(prefix, "140.82.112.3"), "2001:67c:2960:6464::8c52:7003")

    def test_parse_connect(self):
        for target, expected in (
                ("example.com:443", ("example.com", 443)),
                ("[2001:db8::a]:443", ("2001:db8::a", 443)),
                ("2001:db8::a:443", ("2001:db8::a", 443)),      # no brackets
                ("64:ff9b::b81b:7b70:443", ("64:ff9b::b81b:7b70", 443))):
            self.assertEqual(P.parse_connect(target), expected)
        for target in ("a:b:443", ":443", "[::1]", "2001:db8::a", "1:2:443"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                P.parse_connect(target)

    def test_parse_forward(self):
        host, port, head, _ = P.parse_forward(b"GET http://[2001:db8::1]:81/p HTTP/1.1\r\n\r\n")
        self.assertEqual((host, port), ("2001:db8::1", 81))
        self.assertIn(b"Host: [2001:db8::1]:81", head)
        with self.assertRaises(ValueError):
            P.parse_forward(b"GET https://a/ HTTP/1.1\r\n\r\n")

    def test_falls_back_to_nat64_when_ipv4_unreachable(self):
        tried = []

        async def fake_open(host, port, **kw):
            tried.append(host)
            if host == "192.0.2.10" or host == "93.184.216.34":
                raise OSError(P.errno.ENETUNREACH, "down")
            return "reader", "writer"

        async def run():
            loop = asyncio.get_running_loop()

            async def fake_dns(*a, **kw):
                return [(socket.AF_INET, 1, 6, "", ("93.184.216.34", 443))]

            prefix = P.ipaddress.ip_network("2001:db8:64::/96")
            with mock.patch.object(loop, "getaddrinfo", fake_dns), \
                    mock.patch.object(P.asyncio, "open_connection", fake_open), \
                    mock.patch.object(P, "NAT64_PREFIXES", [prefix]):
                P._v4_down_until = 0.0
                return await P.dial("example.test", 443)

        self.assertEqual(asyncio.run(run())[2], "nat64")
        self.assertEqual(tried, ["93.184.216.34", "2001:db8:64::5db8:d822"])


if __name__ == "__main__":
    unittest.main()
