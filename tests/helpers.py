"""Shared test helpers: run the proxy on a spare port, and small local sites."""
import importlib.util
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROXY = ROOT / "ipv6-connect-proxy.py"


def load_proxy_module():
    spec = importlib.util.spec_from_file_location("proxy_under_test", PROXY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port(host="127.0.0.1", family=socket.AF_INET):
    with socket.socket(family) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def clean_env(**extra):
    """The caller's environment without anything that would change the proxy or script."""
    drop = ("PROXY_", "ALLOWED_", "NAT64_", "FAKE_", "IPV6_PROXY_", "XDG_", "MAX_", "LOG", "METRICS_", "MONITORING", "BLOCKED_", "CLIENT_")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(drop) and not k.lower().endswith("_proxy")}
    env.update(extra)
    return env


class Proxy:
    """The proxy as a subprocess. Defaults allow local fake sites as destinations."""

    def __init__(self, **settings):
        self.port = free_port()
        env = {"PROXY_PORT": str(self.port), "ALLOWED_DESTINATIONS": "127.0.0.0/8",
               "NAT64_PREFIXES": "", "ALLOWED_PORTS": "*"}
        env.update(settings)
        self.logfile = tempfile.NamedTemporaryFile("w+", delete=False)
        self.proc = subprocess.Popen([sys.executable, str(PROXY)], env=clean_env(**env),
                                     stdout=self.logfile, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 10
        while "listening" not in self.log():
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("proxy did not start: " + self.log())
            time.sleep(0.05)

    def log(self):
        return Path(self.logfile.name).read_text()

    def connect(self, host="127.0.0.1", family=socket.AF_INET):
        s = socket.socket(family)
        s.settimeout(10)
        try:
            s.connect((host, self.port))
        except OSError:
            s.close()
            raise
        return s

    def request(self, data, **kw):
        """Send data and return everything the proxy sends until it closes."""
        with self.connect(**kw) as s:
            s.sendall(data)
            return read_all(s)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.logfile.close()
        os.unlink(self.logfile.name)


def read_all(s):
    out = b""
    try:
        while chunk := s.recv(65536):
            out += chunk
    except ConnectionResetError:
        pass
    return out


def read_head(s):
    out = b""
    while b"\r\n\r\n" not in out:
        chunk = s.recv(1)
        if not chunk:
            break
        out += chunk
    return out


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class _Echo(socketserver.BaseRequestHandler):
    def handle(self):
        while data := self.request.recv(65536):
            self.request.sendall(data)


class _Http(socketserver.BaseRequestHandler):
    def handle(self):
        self.server.heads.append(read_head(self.request))
        self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                             b"Connection: close\r\n\r\nok")


class Site:
    def __init__(self, kind="echo"):
        self.server = _Server(("127.0.0.1", 0), _Echo if kind == "echo" else _Http)
        self.server.heads = []
        self.port = self.server.server_address[1]
        self.heads = self.server.heads
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
