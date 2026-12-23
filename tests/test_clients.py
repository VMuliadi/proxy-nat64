"""Blacklist, whitelist, reload and the commands that edit the lists."""
import json
import signal
import socket
import tempfile
import time
import unittest
from pathlib import Path

from helpers import Proxy, Site, read_head
from test_proxy import connect_request
from test_robustness import proxy_cli
from test_script import Sandbox


def closed_without_reply(s):
    try:
        return s.recv(100) == b""
    except (ConnectionResetError, BrokenPipeError):
        return True


def connect_from(proxy, source):
    s = socket.socket()
    s.settimeout(10)
    s.bind((source, 0))
    s.connect(("127.0.0.1", proxy.port))
    return s


class Running(unittest.TestCase):
    def start(self, lists="", **settings):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lists = Path(tmp.name) / "conf"
        self.lists.write_text(lists)
        self.log_file = Path(tmp.name) / "access.log"
        proxy = Proxy(CLIENT_LISTS_FILE=str(self.lists), LOG_FILE=str(self.log_file), **settings)
        self.addCleanup(proxy.stop)
        return proxy

    def site(self):
        site = Site()
        self.addCleanup(site.stop)
        return site

    def tunnel(self, proxy, source, port):
        s = connect_from(proxy, source)
        self.addCleanup(s.close)
        s.sendall(connect_request(f"127.0.0.1:{port}"))
        self.assertIn(b" 200 ", read_head(s))
        return s

    def reload(self, proxy, lists):
        self.lists.write_text(lists)
        before = proxy.log().count("reload")
        proxy.proc.send_signal(signal.SIGHUP)
        deadline = time.monotonic() + 5
        while proxy.log().count("reload") == before and time.monotonic() < deadline:
            time.sleep(0.05)


class Blocked(Running):
    def test_blacklist_wins_and_nothing_is_sent(self):
        proxy = self.start(BLOCKED_CLIENTS="127.0.0.2", PROXY_AUTH="a:b")
        for _ in range(3):
            with connect_from(proxy, "127.0.0.2") as s:
                self.assertTrue(closed_without_reply(s))
        time.sleep(0.2)
        self.assertEqual(proxy.log().count("127.0.0.2 - blocked client"), 1)
        entries = [json.loads(line) for line in self.log_file.read_text().splitlines()]
        self.assertEqual([e["result"] for e in entries], ["client_blocked"])
        body = proxy.request(b"GET /metrics HTTP/1.1\r\n\r\n")
        self.assertIn(b"ipv6_proxy_blocked_clients_total 3", body)
        health = proxy.request(b"GET /health HTTP/1.1\r\n\r\n").partition(b"\r\n\r\n")[2]
        self.assertEqual(json.loads(health)["connections"]["blocked"], 3)

    def test_neither_list_is_still_rejected(self):
        proxy = self.start(ALLOWED_CLIENTS="127.0.0.1/32", BLOCKED_CLIENTS="127.0.0.2")
        with connect_from(proxy, "127.0.0.3") as s:
            self.assertTrue(closed_without_reply(s))
        self.assertIn("127.0.0.3 - rejected client", proxy.log())


class Reload(Running):
    def test_block_cuts_one_client_and_keeps_the_other(self):
        proxy, port = self.start(), self.site().port
        bad, good = self.tunnel(proxy, "127.0.0.2", port), self.tunnel(proxy, "127.0.0.3", port)
        self.reload(proxy, "BLOCKED_CLIENTS=127.0.0.2\n")
        self.assertTrue(closed_without_reply(bad))
        good.sendall(b"still here")
        self.assertEqual(good.recv(10), b"still here")
        self.assertIn("1 connection(s) closed", proxy.log())
        with connect_from(proxy, "127.0.0.2") as s:
            self.assertTrue(closed_without_reply(s))
        self.reload(proxy, "BLOCKED_CLIENTS=\n")
        self.tunnel(proxy, "127.0.0.2", port)
        self.assertNotIn("Traceback", proxy.log())

    def test_removed_from_whitelist_is_cut(self):
        proxy, port = self.start(), self.site().port
        s = self.tunnel(proxy, "127.0.0.2", port)
        self.reload(proxy, 'ALLOWED_CLIENTS="127.0.0.1/32"\n')
        self.assertTrue(closed_without_reply(s))

    def test_bad_file_changes_nothing(self):
        proxy, port = self.start(BLOCKED_CLIENTS="127.0.0.2"), self.site().port
        self.reload(proxy, "BLOCKED_CLIENTS=not-an-address\n")
        self.assertIn("reload failed", proxy.log())
        with connect_from(proxy, "127.0.0.2") as s:
            self.assertTrue(closed_without_reply(s))
        self.tunnel(proxy, "127.0.0.3", port)


class Edit(unittest.TestCase):
    def edit(self, name, action, address, **env):
        return proxy_cli("--edit-list", name, action, address, **env)

    def test_add_and_remove(self):
        out = self.edit("BLOCKED_CLIENTS", "add", "192.168.1.50", BLOCKED_CLIENTS="10.0.0.0/8")
        self.assertEqual(out.stdout, "10.0.0.0/8,192.168.1.50\n")
        out = self.edit("BLOCKED_CLIENTS", "remove", "10.0.0.0/8", BLOCKED_CLIENTS="10.0.0.0/8")
        self.assertEqual((out.returncode, out.stdout), (0, "\n"))

    def test_refusals(self):
        for name, action, address, env in (
                ("BLOCKED_CLIENTS", "add", "127.0.0.1", {}),
                ("BLOCKED_CLIENTS", "add", "0.0.0.0/0", {}),
                ("BLOCKED_CLIENTS", "add", "::1", {}),
                ("BLOCKED_CLIENTS", "remove", "192.0.2.1", {}),
                ("ALLOWED_CLIENTS", "remove", "10.0.0.0/8", {"ALLOWED_CLIENTS": "10.0.0.0/8"}),
                ("ALLOWED_CLIENTS", "remove", "192.168.1.5", {}),
                ("ALLOWED_CLIENTS", "add", "nonsense", {})):
            with self.subTest(address=address, action=action):
                out = self.edit(name, action, address, **env)
                self.assertEqual(out.returncode, 1)
                self.assertEqual(out.stdout, "")
                self.assertNotIn("Traceback", out.stderr)


class Commands(Sandbox):
    def test_block_unblock_writes_file_and_reloads(self):
        self.conf.write_text("# mine\nPROXY_PORT=19000\n")
        self.ok("block", {"address": "192.168.1.50"})
        self.assertIn("BLOCKED_CLIENTS=192.168.1.50\n", self.conf.read_text())
        self.assertIn("reload ipv6-connect-proxy.service", self.calls())
        self.assertIn("192.168.1.50/32", self.ok("clients"))
        self.ok("unblock", {"address": "192.168.1.50"})
        self.assertIn("BLOCKED_CLIENTS=\n", self.conf.read_text())
        self.assertIn("# mine", self.conf.read_text())

    def test_allow_and_disallow(self):
        self.ok("allow", {"address": "203.0.113.0/24"})
        self.assertIn("203.0.113.0/24", self.conf.read_text())
        self.ok("disallow", {"address": "203.0.113.0/24"})
        self.assertNotIn("203.0.113.0/24", self.conf.read_text())

    def test_refused_change_leaves_file_alone(self):
        self.conf.write_text("ALLOWED_CLIENTS=10.0.0.0/8\n")
        for action, address in (("block", "127.0.0.1"), ("disallow", "10.0.0.0/8"), ("block", "")):
            with self.subTest(action=action, address=address):
                self.assertNotEqual(self.run_play(action, {"address": address}).returncode, 0)
                self.assertEqual(self.conf.read_text(), "ALLOWED_CLIENTS=10.0.0.0/8\n")


if __name__ == "__main__":
    unittest.main()
