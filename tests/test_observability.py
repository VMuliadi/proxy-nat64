"""Log file and Prometheus metrics."""
import base64
import datetime
import json
import os
import re
import stat
import tempfile
import time
import unittest
from pathlib import Path

from helpers import Proxy, Site, load_proxy_module, read_head
from test_proxy import connect_request
from test_robustness import proxy_cli
from test_script import Sandbox

P = load_proxy_module()

try:
    from prometheus_client.parser import text_string_to_metric_families
except ImportError:                # optional: CI installs it
    text_string_to_metric_families = None

SAMPLE = re.compile(r'[a-z0-9_]+(\{[a-z]+="[^"]*"(,[a-z]+="[^"]*")*\})? -?[0-9.]+')


class Logged(unittest.TestCase):
    settings = {}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "logs" / "access.log"
        self.proxy = Proxy(LOG_FILE=str(self.path), **self.settings)
        self.addCleanup(self.proxy.stop)

    def site(self, kind="echo"):
        site = Site(kind)
        self.addCleanup(site.stop)
        return site

    def entries(self, count):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            lines = self.path.read_text().splitlines() if self.path.exists() else []
            if len(lines) >= count:
                break
            time.sleep(0.05)
        return [json.loads(line) for line in lines]

    def get(self, path, headers=""):
        reply = self.proxy.request(f"GET {path} HTTP/1.1\r\n{headers}\r\n".encode())
        head, _, body = reply.partition(b"\r\n\r\n")
        return head.decode(), body.decode()


class Fields(Logged):
    def test_successful_tunnel(self):
        port = self.site().port
        with self.proxy.connect() as s:
            s.sendall(connect_request(f"127.0.0.1:{port}"))
            read_head(s)
            s.sendall(b"hello")
            s.recv(5)
        entry = self.entries(1)[0]
        expected = {"client": "127.0.0.1", "protocol": "connect", "host": "127.0.0.1",
                    "port": port, "route": "v4", "result": "ok", "status": 200,
                    "sent": 5, "received": 5}
        self.assertEqual({k: entry[k] for k in expected}, expected)
        self.assertIsNotNone(datetime.datetime.fromisoformat(entry["time"]).tzinfo)
        self.assertGreaterEqual(entry["duration_ms"], entry["connect_ms"])
        self.assertNotIn("user", entry)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_plain_http_and_failures(self):
        site = self.site("http")
        self.proxy.request(f"GET http://127.0.0.1:{site.port}/ HTTP/1.1\r\n\r\n".encode())
        self.proxy.request(connect_request("192.168.0.1:443"))
        self.proxy.request(connect_request("127.0.0.1:1"))
        self.proxy.request(b"nonsense\r\n\r\n")
        entries = self.entries(4)
        got = [(e["result"], e["status"]) for e in entries]
        self.assertEqual(got, [("ok", 200), ("destination_refused", 403),
                               ("upstream_failed", 502), ("bad_request", 400)])
        self.assertEqual(entries[0]["method"], "GET")
        self.assertEqual(entries[1]["route"], "none")
        self.assertNotIn("connect_ms", entries[2])
        self.assertEqual(entries[2]["error"], "ConnectionRefusedError")

    def test_scrapes_are_not_logged_or_counted(self):
        self.get("/health")
        self.get("/metrics")
        self.proxy.request(connect_request("x"))
        self.assertEqual([e["result"] for e in self.entries(1)], ["bad_request"])
        body = self.get("/metrics")[1]
        self.assertEqual(sum(int(line.rsplit(" ", 1)[1]) for line in body.splitlines()
                             if line.startswith("ipv6_proxy_connections_total")), 1)


class Refusals(Logged):
    settings = {"ALLOWED_PORTS": "443", "MAX_PER_CLIENT": "1", "ALLOWED_DESTINATIONS": ""}

    def test_port_and_limit(self):
        self.proxy.request(connect_request("192.0.2.1:25"))
        with self.proxy.connect():
            time.sleep(0.2)
            self.proxy.request(connect_request("192.0.2.1:443"))
        entries = self.entries(2)
        self.assertEqual([(e["result"], e["status"]) for e in entries][:2],
                         [("port_refused", 403), ("over_limit", 503)])


class RejectedClient(Logged):
    settings = {"ALLOWED_CLIENTS": "10.0.0.0/8"}

    def test_logged_once_counted_each_time(self):
        for _ in range(3):
            with self.proxy.connect() as s:
                self.assertEqual(s.recv(10), b"")
        entries = self.entries(1)
        self.assertEqual([(e["result"], e["status"]) for e in entries], [("client_rejected", 0)])


class Password(Logged):
    settings = {"PROXY_AUTH": "alice:s3cret", "PROXY_AUTH_EXEMPT": ""}

    def basic(self, password):
        return base64.b64encode(f"alice:{password}".encode()).decode()

    def test_metrics_need_a_login_in_either_header(self):
        self.assertIn(" 407 ", self.get("/metrics")[0])
        self.assertIn(" 407 ", self.get("/metrics", f"Authorization: Basic {self.basic('no')}\r\n")[0])
        for header in ("Authorization", "Proxy-Authorization"):
            head, body = self.get("/metrics", f"{header}: Basic {self.basic('s3cret')}\r\n")
            self.assertIn(" 200 ", head)
            self.assertIn("ipv6_proxy_info", body)

    def test_authorization_header_does_not_open_the_proxy(self):
        reply = self.proxy.request(
            f"CONNECT 127.0.0.1:443 HTTP/1.1\r\nAuthorization: Basic {self.basic('s3cret')}"
            "\r\n\r\n".encode())
        self.assertIn(b" 407 ", reply)

    def test_no_password_anywhere(self):
        port = self.site().port
        self.proxy.request(connect_request(f"127.0.0.1:{port}"))
        good = f"Proxy-Authorization: Basic {self.basic('s3cret')}\r\n"
        with self.proxy.connect() as s:
            s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n{good}\r\n".encode())
            read_head(s)
        entries = self.entries(2)
        self.assertEqual(entries[0]["result"], "auth_failed")
        self.assertEqual(entries[1]["user"], "alice")
        _, body = self.get("/metrics", good)
        for text in (self.path.read_text(), body, self.proxy.log()):
            self.assertNotIn("s3cret", text)
            self.assertNotIn(self.basic("s3cret"), text)


class Prometheus(Logged):
    def test_text_format(self):
        with self.proxy.connect() as s:
            s.sendall(connect_request(f"127.0.0.1:{self.site().port}"))
            read_head(s)
        self.entries(1)
        head, body = self.get("/metrics")
        self.assertIn("text/plain; version=0.0.4", head)
        for line in body.splitlines():
            if not line.startswith("#"):
                self.assertTrue(SAMPLE.fullmatch(line.replace("+Inf", "0")), line)
        self.assertIn('ipv6_proxy_connections_total{client="127.0.0.1",route="v4",'
                      'result="ok",status="200"} 1', body)
        self.assertIn('ipv6_proxy_connect_seconds_count{route="v4"} 1', body)
        self.assertIn("ipv6_proxy_open_connections 0", body)
        if text_string_to_metric_families:
            families = {f.name: f for f in text_string_to_metric_families(body)}
            self.assertEqual(families["ipv6_proxy_connect_seconds"].type, "histogram")
            self.assertEqual(families["ipv6_proxy_connections"].type, "counter")


class Unwritable(unittest.TestCase):
    def test_traffic_continues_and_warns_once(self):
        site = Site()
        self.addCleanup(site.stop)
        proxy = Proxy(LOG_FILE="/proc/no-such-place/access.log")
        self.addCleanup(proxy.stop)
        for _ in range(3):
            with proxy.connect() as s:
                s.sendall(connect_request(f"127.0.0.1:{site.port}"))
                self.assertIn(b" 200 ", read_head(s))
                s.sendall(b"ok")
                self.assertEqual(s.recv(2), b"ok")
        time.sleep(0.3)
        self.assertEqual(proxy.log().count("warning: cannot write"), 1)


class Rotation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "access.log"
        self.now = datetime.datetime(2026, 3, 1, 23, 59).timestamp()

    def access_log(self, keep=14):
        out = P.AccessLog(str(self.path), keep, clock=lambda: self.now)
        self.addCleanup(out.close)
        return out

    def names(self):
        return sorted(p.name for p in self.folder.iterdir())

    def test_new_file_after_midnight(self):
        out = self.access_log()
        out.write({"n": 1})
        self.now += 120
        out.write({"n": 2})
        self.assertEqual(self.names(), ["access.log", "access.log.2026-03-01"])
        self.assertEqual((self.folder / "access.log.2026-03-01").read_text(), '{"n": 1}\n')
        self.assertEqual(self.path.read_text(), '{"n": 2}\n')

    def test_old_files_removed(self):
        out = self.access_log(keep=2)
        for n in range(5):
            out.write({"n": n})
            self.now += 86400
        self.assertEqual(self.names(), ["access.log", "access.log.2026-03-03",
                                        "access.log.2026-03-04"])

    def test_keep_all(self):
        out = self.access_log(keep=0)
        for n in range(4):
            out.write({"n": n})
            self.now += 86400
        self.assertEqual(len(self.names()), 4)

    def test_file_from_an_earlier_run_is_rotated_by_its_date(self):
        self.path.write_text("old\n")
        os.utime(self.path, (self.now - 3 * 86400,) * 2)
        self.access_log().write({"n": 1})
        self.assertEqual(self.names(), ["access.log", "access.log.2026-02-26"])

    def test_same_day_restart_appends(self):
        self.path.write_text("earlier\n")
        os.utime(self.path, (self.now, self.now))
        self.access_log().write({"n": 1})
        self.assertEqual(self.path.read_text(), 'earlier\n{"n": 1}\n')


class Cap(unittest.TestCase):
    def test_later_clients_are_other(self):
        P.configure({})
        metrics = P.Metrics()
        for i in range(257):
            metrics.finished(f"10.0.{i // 256}.{i % 256}", "v6", "ok", 1, 2, 0.1, 1.0)
        self.assertEqual(len(metrics.clients), 256)
        self.assertIn('client="other"', metrics.render())


class MonitoringOff(Logged):
    settings = {"MONITORING": "0"}

    def test_no_metrics_and_no_file(self):
        self.assertIn(" 404 ", self.get("/metrics")[0])
        self.assertIn(" 200 ", self.get("/health")[0])
        self.proxy.request(connect_request("x"))
        time.sleep(0.2)
        self.assertFalse(self.path.exists())


class Settings(unittest.TestCase):
    def test_path_resolution(self):
        for env, expected in (
                ({"HOME": "/h"}, "/h/.local/state/ipv6-proxy/a.log"),
                ({"HOME": "/h", "XDG_STATE_HOME": "/s"}, "/s/ipv6-proxy/a.log"),
                ({"HOME": "/h", "LOGS_DIRECTORY": "/var/log/ipv6-proxy"},
                 "/var/log/ipv6-proxy/a.log")):
            self.assertEqual(P.log_path("a.log", env), expected)
        self.assertEqual(P.log_path("/x/a.log", {}), "/x/a.log")

    def test_bad_values(self):
        for name, value in (("LOG_KEEP_DAYS", "-1"), ("METRICS_MAX_CLIENTS", "x"),
                            ("LOG_FILE", "/tmp"), ("MONITORING", "off")):
            result = proxy_cli("--check-config", **{name: value})
            self.assertEqual(result.returncode, 1, name)
            self.assertTrue(result.stderr.startswith(name), result.stderr)


class Script(Sandbox):
    def test_status_shows_path_and_folder_is_private(self):
        self.conf.write_text("LOG_FILE=access.log\n")
        self.ok("on")
        folder = self.path(".local/state/ipv6-proxy")
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertIn(str(folder / "access.log"), self.ok("status"))

    def test_monitoring_variable(self):
        self.ok("install", {"monitoring": "false"})
        self.assertIn("MONITORING=0", self.conf.read_text().splitlines())
        self.assertIn("log:     no file", self.ok("status"))
        self.ok("start", {"monitoring": True})
        lines = self.conf.read_text().splitlines()
        self.assertIn("MONITORING=1", lines)
        self.assertNotIn("MONITORING=0", lines)
        self.assertNotEqual(self.run_play("stop", {"monitoring": False}).returncode, 0)


if __name__ == "__main__":
    unittest.main()
