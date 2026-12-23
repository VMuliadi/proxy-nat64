#!/usr/bin/env python3
"""IPv6-first HTTP and SOCKS5 proxy for hosts whose IPv4 WAN is down.

Handles https:// via CONNECT tunnels, plain http:// by forwarding absolute-form
requests (one request per connection), and SOCKS5 CONNECT on the same port.
GET /health on the proxy port returns JSON state, GET /metrics returns Prometheus
metrics. With LOG_FILE set, each connection is also written there as one JSON line.
Outbound traffic leaves over IPv6; IPv4 is only a short-timeout fallback and is
remembered as down for V4_DOWN_TTL seconds after a network-unreachable or timeout
error. While IPv4 is down, IPv4 destinations are reached through the NAT64
gateways in NAT64_PREFIXES. The log route field is v6, v4 or nat64.
Listens on IPv4 (PROXY_BIND, default 127.0.0.1) and, only if PROXY_BIND6 is set,
on IPv6. Accepts clients only from ALLOWED_CLIENTS. Refuses non-global
destinations except ALLOWED_DESTINATIONS. All settings are environment variables.
"""
import argparse
import asyncio
import base64
import binascii
import datetime
import errno
import hashlib
import hmac
import ipaddress
import json
import os
import re
import signal
import socket
import sys
import time
from urllib.parse import quote, urlsplit

VERSION = "0.1.0"

REJECT_LOG_INTERVAL = 60  # log a rejected client at most once per this many s
NAT64_MAX_ADDRS = 2       # IPv4 addresses per host to try through NAT64

DEFAULT_CLIENTS = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
# Third-party public NAT64 gateways.
DEFAULT_NAT64 = "2001:67c:2960:6464::/96,2a01:4f9:c010:3f02:64::/96"
DEFAULT_PORTS = "80,443"
DEFAULT_AUTH_EXEMPT = "127.0.0.0/8,::1/128"
CONNECT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)      # seconds
DURATION_BUCKETS = (1, 10, 60, 300, 1800, 3600)              # seconds
# result -> the HTTP status of the connection, or what HTTP would have used for SOCKS5
RESULT_STATUS = {"ok": 200, "idle": 200, "stopped": 200, "bad_request": 400,
                 "port_refused": 403, "destination_refused": 403, "auth_failed": 407,
                 "upstream_failed": 502, "over_limit": 503, "client_rejected": 0,
                 "client_blocked": 0}
LOOPBACK = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))
CLIENT_LISTS = ("ALLOWED_CLIENTS", "BLOCKED_CLIENTS")     # re-read on SIGHUP
# Printable ASCII without space, quotes, backslash and comma.
WELL_KNOWN_NAT64 = ipaddress.ip_network("64:ff9b::/96")
DISCOVERY_NAME = "ipv4only.arpa"            # RFC 7050
_DISCOVERY_V4 = (0xC00000AA, 0xC00000AB)    # 192.0.0.170 and .171
_CRED_CHARS = re.compile(r"[!#-&(-+\--\[\]-~]+")


# Set by configure().
LISTEN = ALLOWED_CLIENTS = ALLOWED_DESTINATIONS = NAT64_PREFIXES = None
DIAL_TIMEOUT = V4_TIMEOUT = V4_DOWN_TTL = NAT64_TIMEOUT = NAT64_DOWN_TTL = SHUTDOWN_GRACE = None
ALLOWED_PORTS = MAX_CONNECTIONS = MAX_PER_CLIENT = IDLE_TIMEOUT = None
PROXY_AUTH = PROXY_AUTH_EXEMPT = None
LISTEN6 = NAT64_AUTO = None
LOG_FILE = LOG_KEEP_DAYS = METRICS_MAX_CLIENTS = MONITORING = None
BLOCKED_CLIENTS = None


class ConfigError(Exception):
    """One or more settings are invalid. args holds one message per setting."""


def configure(env):
    """Read every setting from env into module globals. Raises ConfigError."""
    errors = []

    def number(name, default, low, high=float("inf"), integer=False):
        text = env.get(name, "").strip()
        if not text:
            return default
        try:
            value = int(text) if integer else float(text)
        except ValueError:
            errors.append(f"{name}: not a {'whole number' if integer else 'number'}: {text!r}")
            return default
        if not low <= value <= high:
            allowed = f"at least {low}" if high == float("inf") else f"from {low} to {high}"
            errors.append(f"{name}: must be {allowed}: {text!r}")
            return default
        return value

    def networks(name, default, text=None):
        try:
            return [ipaddress.ip_network(n.strip())
                    for n in (env.get(name, default) if text is None else text).split(",")
                    if n.strip()]
        except ValueError as e:
            errors.append(f"{name}: {e}")
            return []

    def ports(name, default):
        text = env.get(name, "").strip() or default
        if text == "*":
            return [(1, 65535)]
        ranges = []
        for item in text.split(","):
            m = re.fullmatch(r"\s*([0-9]{1,5})\s*(?:-\s*([0-9]{1,5})\s*)?", item)
            low, high = (int(m[1]), int(m[2] or m[1])) if m else (0, 0)
            if not 0 < low <= high < 65536:
                errors.append(f"{name}: not a port or range: {item.strip()!r}")
            ranges.append((low, high))
        return ranges

    def credentials(name):
        pairs = []
        for number_, item in enumerate(env.get(name, "").split(","), 1):
            if not item.strip():
                continue
            user, _, password = item.strip().partition(":")
            if not (_CRED_CHARS.fullmatch(user) and _CRED_CHARS.fullmatch(password)):
                # never put the value in the message: it contains a password
                errors.append(f"{name}: entry {number_} is not user:password, or has a space, "
                              "quote, backslash or non-ASCII character")
                continue
            pairs.append((user, password))
        return pairs

    values = {
        "ALLOWED_PORTS": ports("ALLOWED_PORTS", DEFAULT_PORTS),
        "MAX_CONNECTIONS": number("MAX_CONNECTIONS", 512, 0, integer=True),   # 0: no limit
        "MAX_PER_CLIENT": number("MAX_PER_CLIENT", 128, 0, integer=True),     # 0: no limit
        "IDLE_TIMEOUT": number("IDLE_TIMEOUT", 600, 0),                       # 0: no limit
        "PROXY_AUTH": credentials("PROXY_AUTH"),                              # empty: off
        "PROXY_AUTH_EXEMPT": networks("PROXY_AUTH_EXEMPT", DEFAULT_AUTH_EXEMPT),
        "DIAL_TIMEOUT": number("DIAL_TIMEOUT", 10, 0.1),        # IPv6 connect timeout (s)
        "V4_TIMEOUT": number("V4_TIMEOUT", 3, 0.1),             # IPv4 fallback connect timeout (s)
        "V4_DOWN_TTL": number("V4_DOWN_TTL", 60, 0),            # skip IPv4 this long after a failure
        "NAT64_TIMEOUT": number("NAT64_TIMEOUT", 5, 0.1),       # connect timeout per gateway (s)
        "NAT64_DOWN_TTL": number("NAT64_DOWN_TTL", 60, 0),      # skip a gateway this long
        "SHUTDOWN_GRACE": number("SHUTDOWN_GRACE", 10, 0),      # wait for open connections on stop
    }
    bind = env.get("PROXY_BIND", "").strip() or "127.0.0.1"
    try:
        ipaddress.IPv4Address(bind)
    except ValueError:
        errors.append(f"PROXY_BIND: not an IPv4 address: {bind!r}")
    values["LISTEN"] = (bind, number("PROXY_PORT", 18118, 1, 65535, integer=True))
    values["ALLOWED_CLIENTS"] = networks("ALLOWED_CLIENTS", DEFAULT_CLIENTS)
    values["BLOCKED_CLIENTS"] = networks("BLOCKED_CLIENTS", "")   # always wins over allowed
    # Non-global networks that clients may reach through the proxy. Empty: none.
    values["ALLOWED_DESTINATIONS"] = networks("ALLOWED_DESTINATIONS", "")
    bind6 = env.get("PROXY_BIND6", "").strip()           # empty: no IPv6 listener
    if bind6:
        try:
            ipaddress.IPv6Address(bind6)
        except ValueError:
            errors.append(f"PROXY_BIND6: not an IPv6 address: {bind6!r}")
        if not any(n.version == 6 for n in values["ALLOWED_CLIENTS"]):
            errors.append("PROXY_BIND6: needs an IPv6 network in ALLOWED_CLIENTS")
    values["LISTEN6"] = bind6
    words = [w.strip() for w in env.get("NAT64_PREFIXES", DEFAULT_NAT64).split(",")]
    values["NAT64_AUTO"] = "auto" in words
    monitoring = env.get("MONITORING", "").strip() or "1"   # 0: no /metrics, no log file
    if monitoring not in ("0", "1"):
        errors.append(f"MONITORING: not 0 or 1: {monitoring!r}")
    values["MONITORING"] = monitoring != "0"
    log_file = env.get("LOG_FILE", "").strip() if values["MONITORING"] else ""   # empty: no file
    if log_file:
        log_file = log_path(log_file, env)
        if log_file.endswith(os.sep) or os.path.isdir(log_file):
            errors.append(f"LOG_FILE: is a folder, not a file: {log_file!r}")
    values["LOG_FILE"] = log_file
    values["LOG_KEEP_DAYS"] = number("LOG_KEEP_DAYS", 14, 0, integer=True)    # 0: keep all
    values["METRICS_MAX_CLIENTS"] = number("METRICS_MAX_CLIENTS", 256, 0, integer=True)
    values["NAT64_PREFIXES"] = networks(   # empty disables
        "NAT64_PREFIXES", "", ",".join(w for w in words if w != "auto"))
    for n in values["NAT64_PREFIXES"]:
        if n.version != 6 or n.prefixlen != 96:
            errors.append(f"NAT64_PREFIXES: {n} is not an IPv6 /96")
    if errors:
        raise ConfigError(*errors)
    globals().update(values)


def log_path(name, env):
    """A relative LOG_FILE goes in the log folder: systemd's, else the user's state folder."""
    if name.startswith("~"):
        name = os.path.expanduser(name)
    if os.path.isabs(name):
        return name
    base = env.get("LOGS_DIRECTORY", "").split(":")[0]
    if not base:
        state = env.get("XDG_STATE_HOME", "") or os.path.join(
            env.get("HOME") or os.path.expanduser("~"), ".local", "state")
        base = os.path.join(state, "ipv6-proxy")
    return os.path.join(base, name)

configure({})             # defaults, so importing the module needs no environment

_v4_down_until = 0.0
_nat64_down = {}          # prefix -> monotonic time until which it is skipped
_reject_seen = {}
_clients = {}             # client IP -> open connections
_discovered = []          # NAT64 prefixes found through DNS64
_discover_next = 0.0
_stats = {"total": 0, "v6": 0, "v4": 0, "nat64": 0, "refused": 0, "failed": 0, "blocked": 0}
_active = {}              # handler task -> (client IP, its writer)
_started = time.monotonic()
_start_time = time.time()
access_log = None         # AccessLog when LOG_FILE is set

def log(msg):
    print(msg, flush=True)

class AccessLog:
    """JSON lines file, one object per connection, a new file each day.

    A fault here must never affect traffic: it is reported once and the file is
    tried again the next day."""

    def __init__(self, path, keep_days, clock=time.time):
        self.path, self.keep_days, self.clock = path, keep_days, clock
        self.file = self.day = None
        self.broken = False

    def today(self):
        return datetime.date.fromtimestamp(self.clock())      # local time

    def write(self, entry):
        try:
            today = self.today()
            if today != self.day:
                self.open(today)
            if self.file:
                self.file.write(json.dumps(entry) + "\n")
                self.file.flush()
                self.broken = False
        except (OSError, ValueError) as e:
            if not self.broken:
                log(f"warning: cannot write {self.path}: {e}; traffic is not affected")
            self.broken = True
            self.close()

    def open(self, today):
        self.close()
        previous, self.day = self.day, today      # a failed open is not retried until tomorrow
        folder = os.path.dirname(self.path) or "."
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.path.isfile(self.path):
            if previous is None:                  # just started: the file's own date
                previous = datetime.date.fromtimestamp(os.path.getmtime(self.path))
            if previous < today:
                self.rotate(previous)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.fchmod(fd, 0o600)
        self.file = os.fdopen(fd, "a", encoding="utf-8")
        self.prune()

    def rotate(self, day):
        target = f"{self.path}.{day.isoformat()}"
        if os.path.exists(target):                # keep both: append to the older one
            with open(self.path, "rb") as source, open(target, "ab") as sink:
                sink.write(source.read())
            os.unlink(self.path)
        else:
            os.rename(self.path, target)

    def prune(self):
        if not self.keep_days:
            return
        folder = os.path.dirname(self.path) or "."
        old = re.compile(re.escape(os.path.basename(self.path)) + r"\.\d{4}-\d{2}-\d{2}")
        files = sorted(f for f in os.listdir(folder) if old.fullmatch(f))
        for name in files[:-self.keep_days]:
            os.unlink(os.path.join(folder, name))

    def close(self):
        if self.file:
            try:
                self.file.close()
            except OSError:
                pass
            self.file = None

class Histogram:
    def __init__(self, buckets):
        self.buckets = buckets
        self.counts = [0] * len(buckets)
        self.count, self.sum = 0, 0.0

    def observe(self, value):
        self.count += 1
        self.sum += value
        for i, bound in enumerate(self.buckets):
            if value <= bound:
                self.counts[i] += 1              # cumulative, as Prometheus expects

    def lines(self, name, labels=""):
        inner = labels + "," if labels else ""
        for bound, count in zip(self.buckets, self.counts):
            yield f'{name}_bucket{{{inner}le="{bound}"}} {count}'
        yield f'{name}_bucket{{{inner}le="+Inf"}} {self.count}'
        suffix = f"{{{labels}}}" if labels else ""
        yield f"{name}_sum{suffix} {round(self.sum, 6)}"
        yield f"{name}_count{suffix} {self.count}"

class Metrics:
    """Counters in memory, reset when the proxy restarts."""

    def __init__(self):
        self.clients = set()
        self.connections = {}        # (client, route, result, status) -> count
        self.bytes = {}              # (client, direction) -> bytes
        self.connect = {r: Histogram(CONNECT_BUCKETS) for r in ("v6", "v4", "nat64")}
        self.duration = Histogram(DURATION_BUCKETS)
        self.rejected = 0
        self.blocked = 0

    def client_label(self, client):
        if client not in self.clients:
            if len(self.clients) >= METRICS_MAX_CLIENTS:
                return "other"
            self.clients.add(client)
        return client

    def finished(self, client, route, result, sent, received, connect, duration):
        client = self.client_label(client)
        key = (client, route, result, RESULT_STATUS[result])
        self.connections[key] = self.connections.get(key, 0) + 1
        for direction, amount in (("sent", sent), ("received", received)):
            self.bytes[client, direction] = self.bytes.get((client, direction), 0) + amount
        if connect is not None and route in self.connect:
            self.connect[route].observe(connect)
        self.duration.observe(duration)

    def render(self):
        """Prometheus text format."""
        now = time.monotonic()
        out = []

        def metric(name, kind, text, samples):
            out.append(f"# HELP ipv6_proxy_{name} {text}")
            out.append(f"# TYPE ipv6_proxy_{name} {kind}")
            out.extend(samples)

        metric("connections_total", "counter", "Finished connections.", [
            f'ipv6_proxy_connections_total{{client="{c}",route="{r}",result="{x}",status="{s}"}} {n}'
            for (c, r, x, s), n in sorted(self.connections.items())])
        metric("bytes_total", "counter", "Bytes of finished connections, seen from the client.", [
            f'ipv6_proxy_bytes_total{{client="{c}",direction="{d}"}} {n}'
            for (c, d), n in sorted(self.bytes.items())])
        metric("connect_seconds", "histogram", "Time to reach the destination.", [
            line for route, h in self.connect.items()
            for line in h.lines("ipv6_proxy_connect_seconds", f'route="{route}"')])
        metric("connection_duration_seconds", "histogram", "Length of finished connections.",
               self.duration.lines("ipv6_proxy_connection_duration_seconds"))
        metric("open_connections", "gauge", "Connections open now, without this scrape.",
               [f"ipv6_proxy_open_connections {max(0, sum(_clients.values()) - 1)}"])
        metric("rejected_clients_total", "counter", "Connections from clients not allowed.",
               [f"ipv6_proxy_rejected_clients_total {self.rejected}"])
        metric("blocked_clients_total", "counter", "Connections dropped for BLOCKED_CLIENTS.",
               [f"ipv6_proxy_blocked_clients_total {self.blocked}"])
        metric("ipv4_down", "gauge", "1 while IPv4 is marked down.",
               [f"ipv6_proxy_ipv4_down {int(now < _v4_down_until)}"])
        metric("nat64_gateway_up", "gauge", "0 while a NAT64 gateway is being skipped.", [
            f'ipv6_proxy_nat64_gateway_up{{prefix="{p}"}} {int(now >= _nat64_down.get(p, 0.0))}'
            for p in dict.fromkeys([*_discovered, *NAT64_PREFIXES])])
        metric("start_time_seconds", "gauge", "Start of the proxy, as a Unix time.",
               [f"ipv6_proxy_start_time_seconds {int(_start_time)}"])
        metric("info", "gauge", "Version of the proxy.",
               [f'ipv6_proxy_info{{version="{VERSION}"}} 1'])
        return "\n".join(out) + "\n"

metrics = Metrics()

def record(client, result, route="none", sent=0, received=0, connect=None, duration=0.0,
           count=True, write=True, **details):
    """Count one finished connection and write it to the log file."""
    if count:
        if result == "client_rejected":
            metrics.rejected += 1
        elif result == "client_blocked":
            metrics.blocked += 1
            _stats["blocked"] += 1
        else:
            metrics.finished(client, route, result, sent, received, connect, duration)
    if write and access_log:
        entry = {"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                 "client": client}
        for name in ("user", "protocol", "method", "host", "port"):
            if details.get(name) is not None:
                entry[name] = details[name]
        status = details.get("status")
        entry.update(route=route, result=result,
                     status=RESULT_STATUS[result] if status is None else status,
                     sent=sent, received=received)
        if connect is not None:
            entry["connect_ms"] = int(connect * 1000)
        entry["duration_ms"] = int(duration * 1000)
        if details.get("error"):
            entry["error"] = details["error"]
        access_log.write(entry)


def address(ip):
    """ip_address with an IPv4-mapped IPv6 address turned back into IPv4."""
    a = ipaddress.ip_address(ip)
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a

def client_blocked(ip):
    a = address(ip)
    return any(a in n for n in BLOCKED_CLIENTS)

def client_ok(ip):
    a = address(ip)
    return not client_blocked(ip) and any(a in n for n in ALLOWED_CLIENTS)

def read_settings(path):
    """NAME=value lines of the settings file, read the way systemd does."""
    values = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_]*)=(.*?)\s*", line.rstrip("\n"))
            if m:
                value = m[2]
                if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                values[m[1]] = value
    return values

def reload_clients():
    """Take both client lists from CLIENT_LISTS_FILE and cut off clients no longer let in."""
    global ALLOWED_CLIENTS, BLOCKED_CLIENTS
    path = os.environ.get("CLIENT_LISTS_FILE", "")
    if not path:
        log("reload: no CLIENT_LISTS_FILE, client lists unchanged")
        return
    try:
        found = read_settings(path)
        lists = {"ALLOWED_CLIENTS": found.get("ALLOWED_CLIENTS", DEFAULT_CLIENTS),
                 "BLOCKED_CLIENTS": found.get("BLOCKED_CLIENTS", "")}
        new = {name: [ipaddress.ip_network(n.strip()) for n in text.split(",") if n.strip()]
               for name, text in lists.items()}
    except (OSError, ValueError) as e:
        log(f"reload failed, client lists unchanged: {e}")
        return
    if LISTEN6 and not any(n.version == 6 for n in new["ALLOWED_CLIENTS"]):
        log("reload failed, client lists unchanged: PROXY_BIND6 needs an IPv6 network")
        return
    ALLOWED_CLIENTS, BLOCKED_CLIENTS = new["ALLOWED_CLIENTS"], new["BLOCKED_CLIENTS"]
    cut = 0
    for task, (ip, writer) in list(_active.items()):
        if not client_ok(ip):
            writer.transport.abort()
            task.cancel()
            cut += 1
    log(f"reloaded client lists: {len(ALLOWED_CLIENTS)} allowed, "
        f"{len(BLOCKED_CLIENTS)} blocked, {cut} connection(s) closed")

def edit_list(name, action, address_text):
    """The new value of a client list after adding or removing one entry. Raises ValueError."""
    entry = ipaddress.ip_network(address_text)
    current = list(ALLOWED_CLIENTS if name == "ALLOWED_CLIENTS" else BLOCKED_CLIENTS)
    local = any(entry.version == n.version and entry.overlaps(n) for n in LOOPBACK)

    def show(n):
        return str(n.network_address) if n.prefixlen == n.max_prefixlen else str(n)

    if action == "add":
        if name == "BLOCKED_CLIENTS" and local:
            raise ValueError(f"{address_text} includes this host; blocking it would cut off "
                             "local programs")
        if entry not in current:
            current.append(entry)
    elif entry in current:
        if name == "ALLOWED_CLIENTS":
            if len(current) == 1:
                raise ValueError("that is the last allowed entry; nobody could connect")
            if local:
                raise ValueError("local programs need that entry")
        current.remove(entry)
    else:
        wider = [show(n) for n in current
                 if n.version == entry.version and entry.subnet_of(n)]
        hint = f"; it is part of {', '.join(wider)}" if wider else ""
        if wider and name == "ALLOWED_CLIENTS":
            hint += " (use 'block' to keep out a single address)"
        raise ValueError(f"{address_text} is not in the list{hint}")
    return ",".join(show(n) for n in current)

def auth_required(ip):
    a = address(ip)
    return bool(PROXY_AUTH) and not any(a in n for n in PROXY_AUTH_EXEMPT)

def check_password(user, password):
    """Constant-time comparison against every configured pair."""
    given = hashlib.sha256(f"{user}:{password}".encode()).digest()
    found = False
    for u, p in PROXY_AUTH:
        found |= hmac.compare_digest(given, hashlib.sha256(f"{u}:{p}".encode()).digest())
    return found

def basic_user(head, headers=(b"proxy-authorization",)):
    """User name from a valid Basic credentials header, else None."""
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() not in headers:
            continue
        scheme, _, token = value.strip().partition(b" ")
        if scheme.lower() != b"basic":
            return None
        try:
            user, sep, password = base64.b64decode(token.strip(), validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return None
        return user if sep and check_password(user, password) else None
    return None

def port_ok(port):
    return any(low <= port <= high for low, high in ALLOWED_PORTS)

def local_proxy_url():
    """URL for programs on this host, with credentials only if this host needs them."""
    host, port = LISTEN
    if host == "0.0.0.0":
        host = "127.0.0.1"
    login = ""
    if auth_required(host):
        user, password = PROXY_AUTH[0]
        login = f"{quote(user, safe='')}:{quote(password, safe='')}@"
    return f"http://{login}{host}:{port}"

def blocked(ip):
    a = address(ip)
    if any(a in n for n in ALLOWED_DESTINATIONS):
        return False
    if a.version == 6 and any(a in n for n in [WELL_KNOWN_NAT64, *NAT64_PREFIXES, *_discovered]):
        # a NAT64 address: judge the IPv4 address inside it
        return blocked(str(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)))
    return not a.is_global or a.is_multicast

async def nat64_prefixes():
    """Gateways to try: the network's own (if "auto" finds one), then the listed ones."""
    global _discover_next
    if not NAT64_AUTO:
        return NAT64_PREFIXES
    if time.monotonic() >= _discover_next:
        _discover_next = time.monotonic() + 60
        loop = asyncio.get_running_loop()
        try:
            infos = await asyncio.wait_for(loop.getaddrinfo(
                DISCOVERY_NAME, None, family=socket.AF_INET6, type=socket.SOCK_STREAM), 3)
        except (OSError, asyncio.TimeoutError):
            infos = []
        found = []
        for info in infos:
            value = int(ipaddress.IPv6Address(info[4][0]))
            if value & 0xFFFFFFFF in _DISCOVERY_V4:
                prefix = ipaddress.ip_network((value >> 32 << 32, 96))
                if prefix not in found:
                    found.append(prefix)
        _discovered[:] = found
        if found:
            _discover_next = time.monotonic() + 600
    return _discovered + [n for n in NAT64_PREFIXES if n not in _discovered]

HOP_BY_HOP = {b"proxy-connection", b"proxy-authorization", b"connection",
              b"keep-alive", b"te", b"trailer", b"upgrade"}

def parse_forward(head):
    """Absolute-form http:// request head -> (host, port, rewritten_head, target).
    Raises ValueError for anything else (origin-form, https://, bad syntax)."""
    lines = head[:-4].split(b"\r\n")
    parts = lines[0].decode("latin1").split(" ")
    if len(parts) != 3 or not parts[0].isalpha() or not parts[2].startswith("HTTP/1."):
        raise ValueError("bad request line")
    method, uri, ver = parts
    u = urlsplit(uri)
    if u.scheme.lower() != "http" or not u.hostname:
        raise ValueError("not an absolute http:// URI")
    host, port = u.hostname, u.port or 80  # u.port raises ValueError if invalid
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    kept, named, has_host = [], set(), False
    for raw in lines[1:]:
        if not raw or raw[:1] in (b" ", b"\t") or b":" not in raw:
            raise ValueError("bad header line")
        n = raw.partition(b":")[0].strip().lower()
        if n == b"connection":
            named.update(t.strip().lower() for t in raw.partition(b":")[2].split(b","))
        if n == b"host":
            has_host = True
        kept.append((n, raw))
    out = [f"{method} {path} {ver}".encode("latin1")]
    out += [raw for n, raw in kept if n not in HOP_BY_HOP and n not in named]
    if not has_host:
        h = f"[{host}]" if ":" in host else host
        out.append(b"Host: " + (h if port == 80 else f"{h}:{port}").encode("latin1"))
    out.append(b"Connection: close")
    return host, port, b"\r\n".join(out) + b"\r\n\r\n", f"{method} http://{host}:{port}"

def parse_connect(target):
    """CONNECT target "host:port" or "[v6]:port" -> (host, port). Raises ValueError.

    Some clients leave out the brackets (2001:db8::1:443). That is accepted when
    everything before the last colon is an IPv6 address."""
    m = re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]|[^\[\]:/\s]+|[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*):([0-9]{1,5})",
                     target)
    if not m or not 0 < int(m.group(2)) < 65536:
        raise ValueError("bad CONNECT target")
    host = m.group(1)
    if ":" in host and not host.startswith("["):
        ipaddress.IPv6Address(host)              # raises ValueError if it is not one
    return host.strip("[]"), int(m.group(2))

def keepalive(w):
    s = w.get_extra_info("socket")
    if s is None:
        return
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # these names differ between platforms
        for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 15), ("TCP_KEEPCNT", 4)):
            if hasattr(socket, name):
                s.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
    except OSError:
        pass

async def aclose(w):
    if w is None:
        return
    try:
        w.close()
        await asyncio.wait_for(w.wait_closed(), 2)
    except Exception:
        pass

def nat64_addr(prefix, v4):
    return str(ipaddress.IPv6Address(int(prefix.network_address) | int(ipaddress.IPv4Address(v4))))

def net_down(e):
    return (isinstance(e, asyncio.TimeoutError)
            or getattr(e, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH))

async def dial(host, port):
    global _v4_down_until
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    infos.sort(key=lambda i: 0 if i[0] == socket.AF_INET6 else 1)  # IPv6 first
    prefixes = await nat64_prefixes()
    last = OSError(f"no address for {host}")
    v4_unreached = []  # allowed IPv4 addresses that direct IPv4 cannot reach
    for fam, _, _, _, addr in infos:
        if blocked(addr[0]):
            last = PermissionError(f"blocked destination {addr[0]}")
            continue
        v4 = fam == socket.AF_INET
        if v4 and time.monotonic() < _v4_down_until:
            last = OSError("ipv4 marked down")
            v4_unreached.append(addr[0])
            continue
        try:
            r, w = await asyncio.wait_for(
                asyncio.open_connection(addr[0], port, family=fam),
                V4_TIMEOUT if v4 else DIAL_TIMEOUT)
        except Exception as e:
            last = e
            if v4 and net_down(e):
                _v4_down_until = time.monotonic() + V4_DOWN_TTL
                v4_unreached.append(addr[0])
            continue
        if v4:
            _v4_down_until = 0.0
        return r, w, "v4" if v4 else "v6"
    for v4addr in v4_unreached[:NAT64_MAX_ADDRS]:
        for prefix in prefixes:
            if time.monotonic() < _nat64_down.get(prefix, 0.0):
                continue
            try:
                r, w = await asyncio.wait_for(
                    asyncio.open_connection(nat64_addr(prefix, v4addr), port, family=socket.AF_INET6),
                    NAT64_TIMEOUT)
            except Exception as e:
                last = e
                if net_down(e):
                    _nat64_down[prefix] = time.monotonic() + NAT64_DOWN_TTL
                continue
            return r, w, "nat64"
    raise last

async def pipe(r, w, counts, idx, seen):
    """Copy r -> w. On EOF half-close w (write_eof) and leave the other direction running."""
    try:
        while data := await r.read(65536):
            seen[0] = time.monotonic()
            w.write(data)
            await w.drain()
            seen[0] = time.monotonic()
            counts[idx] += len(data)
        if w.can_write_eof():
            w.write_eof()
    except Exception:
        w.close()  # hard error: tear down so the opposite direction ends too

async def relay(cr, cw, ur, uw, counts):
    """Copy both directions. Returns False if stopped for being idle."""
    seen = [time.monotonic()]
    pending = {asyncio.ensure_future(pipe(cr, uw, counts, 0, seen)),
               asyncio.ensure_future(pipe(ur, cw, counts, 1, seen))}
    try:
        while pending:
            wait = None
            if IDLE_TIMEOUT:
                wait = seen[0] + IDLE_TIMEOUT - time.monotonic()
                if wait <= 0:
                    cw.transport.abort()
                    uw.transport.abort()
                    return False
            _, pending = await asyncio.wait(pending, timeout=wait)
        return True
    finally:
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.wait(pending)

async def send(cw, data):
    try:
        cw.write(data)
        await cw.drain()
    except Exception:
        pass

def printable(text):
    """Client-supplied text made safe for one log line."""
    return "".join(c if c.isprintable() else "?" for c in text).replace(" tx=", " tx?")[:300]

class Refuse(Exception):
    """End a request before connecting: (stdout result, bytes to send back, log result)."""

class PortRefused(PermissionError):
    """The destination port is not in ALLOWED_PORTS."""

def http_error(status, headers=""):
    return f"HTTP/1.1 {status}\r\n{headers}\r\n".encode()

def socks_reply(code):
    return bytes((5, code, 0, 1, 0, 0, 0, 0, 0, 0))

def health():
    now = time.monotonic()
    return {
        "status": "ok",
        "version": VERSION,
        "uptime_seconds": int(now - _started),
        "open_connections": sum(_clients.values()) - 1,     # without this request
        "connections": dict(_stats),
        "ipv4_marked_down": now < _v4_down_until,
        "nat64": {str(n): "down" if now < _nat64_down.get(n, 0.0) else "ok"
                  for n in [*_discovered, *NAT64_PREFIXES]},
        "nat64_discovered": [str(n) for n in _discovered],
    }

def local_answer(path):
    """The reply to GET /health or GET /metrics."""
    if path == "/metrics" and not MONITORING:
        return http_error("404 Not Found")
    if path == "/health":
        body, kind = json.dumps(health()).encode(), "application/json"
    else:
        body, kind = metrics.render().encode(), "text/plain; version=0.0.4; charset=utf-8"
    return http_error("200 OK", f"Content-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
                                "Connection: close\r\n") + body

async def read_http(ip, first, cr, info):
    """-> (host, port, target, rewritten head or None for CONNECT, log suffix).

    info collects the fields of the log record, so they survive a refusal."""
    bad = Refuse("400", http_error("400 Bad Request"), "bad_request")
    try:
        head = first + await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 15)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        raise bad from None
    line = head.split(b"\r\n", 1)[0].decode("latin1").split()
    local = len(line) >= 2 and line[0] == "GET" and line[1] in ("/health", "/metrics")
    tunnel = len(line) >= 2 and line[0].upper() == "CONNECT"
    info["protocol"] = "connect" if tunnel else "http"
    who = ""
    if auth_required(ip):
        # a scraper such as Prometheus sends Authorization, not Proxy-Authorization
        names = (b"proxy-authorization", b"authorization") if local else (b"proxy-authorization",)
        user = basic_user(head, names)
        if user is None:
            raise Refuse("407", http_error(
                "407 Proxy Authentication Required",
                'Proxy-Authenticate: Basic realm="ipv6-proxy"\r\n'
                "Content-Length: 0\r\nConnection: close\r\n"), "auth_failed")
        info["user"] = user
        who = f" user={user}"
    if local:
        raise Refuse("health", local_answer(line[1]), None)    # not counted, not logged
    try:
        if tunnel:
            info["target"] = printable(line[1])      # shown in the log even if refused
            host, port = parse_connect(line[1])
            info.update(host=printable(host), port=port)
            return host, port, printable(line[1]), None, who
        host, port, newhead, target = parse_forward(head)
        info.update(method=printable(line[0]), host=printable(host), port=port)
        return host, port, printable(target), newhead, who
    except ValueError:
        raise bad from None

async def read_socks(ip, cr, cw, info):
    """SOCKS5 (RFC 1928, 1929) after the version byte -> (host, port, log suffix)."""
    info["protocol"] = "socks5"
    method = 2 if auth_required(ip) else 0
    offered = await cr.readexactly((await cr.readexactly(1))[0])
    if method not in offered:
        raise Refuse("407" if method else "400", b"\x05\xff",
                     "auth_failed" if method else "bad_request")
    cw.write(bytes((5, method)))
    who = ""
    if method:
        version, length = await cr.readexactly(2)
        user = await cr.readexactly(length)
        password = await cr.readexactly((await cr.readexactly(1))[0])
        user, password = user.decode("latin1"), password.decode("latin1")
        if version != 1 or not check_password(user, password):
            raise Refuse("407", b"\x01\x01", "auth_failed")
        cw.write(b"\x01\x00")
        info["user"] = user
        who = f" user={user}"
    version, command, _, kind = await cr.readexactly(4)
    if version != 5:
        raise Refuse("400", socks_reply(1), "bad_request")
    if kind == 1:
        host = str(ipaddress.IPv4Address(await cr.readexactly(4)))
    elif kind == 4:
        host = str(ipaddress.IPv6Address(await cr.readexactly(16)))
    elif kind == 3:
        host = (await cr.readexactly((await cr.readexactly(1))[0])).decode("latin1")
        if not re.fullmatch(r"[^\s\x00-\x20\x7f-\xff/]+", host):
            raise Refuse("400", socks_reply(1), "bad_request")
    else:
        raise Refuse("400", socks_reply(8), "bad_request")
    port = int.from_bytes(await cr.readexactly(2), "big")
    info.update(host=printable(host), port=port)
    if command != 1:            # only CONNECT: no BIND, no UDP
        raise Refuse("400", socks_reply(7), "bad_request")
    return host, port, who

async def handle(cr, cw):
    peer = cw.get_extra_info("peername")
    ip = peer[0].split("%")[0] if peer else "?"
    if peer and client_blocked(ip):             # first check: nothing is read or sent
        now = time.monotonic()
        if now - _reject_seen.get((ip, "blocked"), -1e9) >= REJECT_LOG_INTERVAL:
            _reject_seen[ip, "blocked"] = now
            log(f"{ip} - blocked client")
            record(ip, "client_blocked", count=False)
        record(ip, "client_blocked", write=False)
        cw.transport.abort()
        return
    if not peer or not client_ok(ip):
        now = time.monotonic()
        if now - _reject_seen.get(ip, -1e9) >= REJECT_LOG_INTERVAL:
            _reject_seen[ip] = now
            log(f"{ip} - rejected client")
            record(ip, "client_rejected", count=False)       # at most one line a minute
        record(ip, "client_rejected", write=False)           # every attempt is counted
        await aclose(cw)
        return
    open_now = _clients.get(ip, 0)
    if ((MAX_PER_CLIENT and open_now >= MAX_PER_CLIENT)
            or (MAX_CONNECTIONS and sum(_clients.values()) >= MAX_CONNECTIONS)):
        log(f"{ip} - over connection limit")
        record(ip, "over_limit")
        try:  # read what was sent, so closing does not reset the reply away
            await asyncio.wait_for(cr.read(65536), 1)
        except Exception:
            pass
        await send(cw, http_error("503 Service Unavailable"))
        await aclose(cw)
        return
    _clients[ip] = open_now + 1
    task = asyncio.current_task()
    _active[task] = ip, cw
    try:
        await session(cr, cw, ip)
    finally:
        del _active[task]
        _clients[ip] -= 1
        if not _clients[ip]:
            del _clients[ip]

async def session(cr, cw, ip):
    keepalive(cw)
    t0 = time.monotonic()
    target, fam, result, uw, who = "?", "-", "ok", None, ""
    socks = False
    counts = [0, 0]  # [client->upstream, upstream->client]
    info = {}        # fields of the log record
    outcome, connect = "ok", None
    try:
        try:
            first = await asyncio.wait_for(cr.readexactly(1), 15)
            socks = first == b"\x05"
            if socks:
                host, port, who = await asyncio.wait_for(read_socks(ip, cr, cw, info), 15)
                target, newhead = printable(f"socks5://{host}:{port}"), None
            else:
                host, port, target, newhead, who = await read_http(ip, first, cr, info)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            raise Refuse("400", socks_reply(1) if socks else http_error("400 Bad Request"),
                         "bad_request") from None
        if not port_ok(port):
            raise PortRefused(f"port {port} not allowed")
        dialing = time.monotonic()
        ur, uw, fam = await dial(host, port)
        connect = time.monotonic() - dialing
        keepalive(uw)
        if newhead is None:
            cw.write(socks_reply(0) if socks else
                     b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await cw.drain()
        else:
            uw.write(newhead)
            await uw.drain()
            counts[0] += len(newhead)
        if not await relay(cr, cw, ur, uw, counts):
            result = outcome = "idle"
    except asyncio.CancelledError:
        result = "stopped"  # shutdown: end quietly, the finally block logs and closes
        outcome = "stopped"
        if connect is None:
            info["status"] = 503
    except Refuse as e:
        result, data, outcome = e.args
        await send(cw, data)
    except PermissionError as e:
        result = "403"
        outcome = "port_refused" if isinstance(e, PortRefused) else "destination_refused"
        await send(cw, socks_reply(2) if socks else http_error("403 Forbidden"))
    except Exception as e:
        result = f"502 {e!r}"
        outcome, info["error"] = "upstream_failed", type(e).__name__
        code = 5 if isinstance(e, ConnectionRefusedError) else 4
        await send(cw, socks_reply(code) if socks else http_error("502 Bad Gateway"))
    finally:
        if result != "health":
            _stats["total"] += 1
            if fam in _stats:
                _stats[fam] += 1
            if result in ("403", "407"):
                _stats["refused"] += 1
            elif result.startswith("502"):
                _stats["failed"] += 1
            duration = time.monotonic() - t0
            if target == "?":
                target = info.get("target", "?")
            log(f"{ip} {target} {fam} tx={counts[0]} rx={counts[1]} "
                f"{duration:.1f}s{who} {result}")
            record(ip, outcome, route="none" if fam == "-" else fam, sent=counts[0],
                   received=counts[1], connect=connect, duration=duration, **info)
        await aclose(uw)
        await aclose(cw)

async def serve():
    active = set()

    async def client(cr, cw):
        task = asyncio.current_task()
        active.add(task)
        try:
            await handle(cr, cw)
        except asyncio.CancelledError:
            cw.close()          # cut off by a reload or by shutdown
        finally:
            active.discard(task)

    global access_log
    if LOG_FILE:
        access_log = AccessLog(LOG_FILE, LOG_KEEP_DAYS)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    loop.add_signal_handler(signal.SIGHUP, reload_clients)
    servers = [await asyncio.start_server(client, *LISTEN, family=socket.AF_INET)]
    where = str(LISTEN)
    if LISTEN6:
        servers.append(await asyncio.start_server(client, LISTEN6, LISTEN[1],
                                                  family=socket.AF_INET6))
        where += f" and [{LISTEN6}]:{LISTEN[1]}"
    log(f"ipv6-connect-proxy {VERSION} listening on {where}")
    await stop.wait()
    for srv in servers:
        srv.close()  # refuse new connections, let open ones finish
    log(f"stopping: {len(active)} open connection(s), waiting up to {SHUTDOWN_GRACE:g}s")
    if active:
        _, late = await asyncio.wait(set(active), timeout=SHUTDOWN_GRACE)
        for task in late:
            task.cancel()
        if late:
            await asyncio.wait(late, timeout=5)
    if access_log:
        access_log.close()

# Every name a settings file may contain: the proxy's own and the playbook's.
FILE_SETTINGS = frozenset("""PROXY_BIND PROXY_PORT ALLOWED_CLIENTS ALLOWED_DESTINATIONS
    NAT64_PREFIXES DIAL_TIMEOUT V4_TIMEOUT V4_DOWN_TTL NAT64_TIMEOUT NAT64_DOWN_TTL
    SHUTDOWN_GRACE PROXY_SERVICES PROXY_SERVICE_VARS NO_PROXY_LIST CHECK_URL CHECK_URL_V4ONLY
    ALLOWED_PORTS MAX_CONNECTIONS MAX_PER_CLIENT IDLE_TIMEOUT PROXY_AUTH PROXY_AUTH_EXEMPT
    PROXY_BIND6 LOG_FILE LOG_KEEP_DAYS METRICS_MAX_CLIENTS BLOCKED_CLIENTS MONITORING""".split())


def read_settings_file(path):
    """The file's settings. It is parsed, never executed, the way systemd reads an
    EnvironmentFile: NAME=value or NAME="value". '$' and '#' are ordinary characters."""
    values = {}
    errors = []
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        return values, errors
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
        if not m:
            errors.append(f"{path} line {number}: not NAME=value")
            continue
        name, value = m[1], m[2]
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name not in FILE_SETTINGS:
            print(f"{path} line {number}: unknown setting {name} (ignored)", file=sys.stderr)
            continue
        values[name] = value
    return values, errors


def dump_settings(values, env):
    """What the playbook needs, as JSON. Works with invalid settings, so 'off' always can."""
    out = {name: value for name, value in values.items() if name != "PROXY_AUTH"}
    pair = values.get("PROXY_AUTH", "").split(",")[0].strip()
    out["auth"] = bool(values.get("PROXY_AUTH"))
    out["auth_header"] = "Basic " + base64.b64encode(pair.encode()).decode() if pair else ""
    off = values.get("MONITORING", "").strip() == "0"
    log_file = "" if off else values.get("LOG_FILE", "").strip()
    out["log_path"] = log_path(log_file, env) if log_file else ""
    return json.dumps(out)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ipv6-connect-proxy.py",
        description="IPv6-first HTTP and SOCKS5 proxy. Settings are environment variables: PROXY_BIND, "
                    "PROXY_PORT, ALLOWED_CLIENTS, ALLOWED_DESTINATIONS, NAT64_PREFIXES, "
                    "DIAL_TIMEOUT, V4_TIMEOUT, V4_DOWN_TTL, NAT64_TIMEOUT, NAT64_DOWN_TTL, "
                    "SHUTDOWN_GRACE, ALLOWED_PORTS, MAX_CONNECTIONS, MAX_PER_CLIENT, IDLE_TIMEOUT, "
                    "PROXY_AUTH, PROXY_AUTH_EXEMPT, PROXY_BIND6, LOG_FILE, LOG_KEEP_DAYS, "
                    "METRICS_MAX_CLIENTS, MONITORING, BLOCKED_CLIENTS. SIGHUP re-reads the client lists from "
                    "CLIENT_LISTS_FILE. See ipv6-proxy.conf.example.")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--check-config", action="store_true",
                        help="validate the settings and exit")
    parser.add_argument("--local-proxy-url", action="store_true",
                        help="print the proxy URL for programs on this host and exit")
    parser.add_argument("--log-path", action="store_true",
                        help="print the log file path (empty: no file) and exit")
    parser.add_argument("--edit-list", nargs=3, metavar=("NAME", "add|remove", "ADDRESS"),
                        help="print a client list with one entry added or removed, and exit")
    parser.add_argument("--show-lists", action="store_true",
                        help="print both client lists and exit")
    parser.add_argument("--config", metavar="FILE",
                        help="take the settings from this file instead of the environment")
    parser.add_argument("--dump-settings", action="store_true",
                        help="with --config: print the file's settings as JSON and exit")
    args = parser.parse_args(argv)
    env = os.environ
    if args.config:
        values, errors = read_settings_file(args.config)
        env = {k: v for k, v in os.environ.items() if k not in FILE_SETTINGS}
        env.update(values)
        if args.dump_settings:
            print(dump_settings(values, env))
            return
        if errors:
            print("\n".join(errors), file=sys.stderr)
            sys.exit(1)
    elif args.dump_settings:
        parser.error("--dump-settings needs --config")
    try:
        configure(env)
    except ConfigError as e:
        for message in e.args:
            print(message, file=sys.stderr)
        sys.exit(1)
    if args.edit_list:
        name, action, entry = args.edit_list
        if name not in CLIENT_LISTS or action not in ("add", "remove"):
            parser.error("unknown list or action")
        try:
            print(edit_list(name, action, entry))
        except ValueError as e:
            print(e, file=sys.stderr)
            sys.exit(1)
    elif args.show_lists:
        print("blocked:", ", ".join(map(str, BLOCKED_CLIENTS)) or "none")
        print("allowed:", ", ".join(map(str, ALLOWED_CLIENTS)) or "none")
    elif args.log_path:
        print(LOG_FILE)
    elif args.local_proxy_url:
        print(local_proxy_url())
    elif not args.check_config:
        asyncio.run(serve())

if __name__ == "__main__":
    main()
