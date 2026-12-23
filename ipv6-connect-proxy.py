#!/usr/bin/env python3
"""IPv6-first HTTP and SOCKS5 proxy for hosts whose IPv4 WAN is down.

Handles https:// via CONNECT tunnels, plain http:// by forwarding absolute-form
requests (one request per connection), and SOCKS5 CONNECT on the same port.
GET /health on the proxy port returns JSON state.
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

VERSION = "0.5.0"

REJECT_LOG_INTERVAL = 60  # log a rejected client at most once per this many s
NAT64_MAX_ADDRS = 2       # IPv4 addresses per host to try through NAT64

DEFAULT_CLIENTS = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
# Third-party public NAT64 gateways.
DEFAULT_NAT64 = "2001:67c:2960:6464::/96,2a01:4f9:c010:3f02:64::/96"
DEFAULT_PORTS = "80,443"
DEFAULT_AUTH_EXEMPT = "127.0.0.0/8,::1/128"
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
    values["NAT64_PREFIXES"] = networks(   # empty disables
        "NAT64_PREFIXES", "", ",".join(w for w in words if w != "auto"))
    for n in values["NAT64_PREFIXES"]:
        if n.version != 6 or n.prefixlen != 96:
            errors.append(f"NAT64_PREFIXES: {n} is not an IPv6 /96")
    if errors:
        raise ConfigError(*errors)
    globals().update(values)


configure({})             # defaults, so importing the module needs no environment

_v4_down_until = 0.0
_nat64_down = {}          # prefix -> monotonic time until which it is skipped
_reject_seen = {}
_clients = {}             # client IP -> open connections
_discovered = []          # NAT64 prefixes found through DNS64
_discover_next = 0.0
_stats = {"total": 0, "v6": 0, "v4": 0, "nat64": 0, "refused": 0, "failed": 0}
_started = time.monotonic()

def log(msg):
    print(msg, flush=True)

def address(ip):
    """ip_address with an IPv4-mapped IPv6 address turned back into IPv4."""
    a = ipaddress.ip_address(ip)
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a

def client_ok(ip):
    a = address(ip)
    return any(a in n for n in ALLOWED_CLIENTS)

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

def basic_user(head):
    """User name from a valid Proxy-Authorization header, else None."""
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() != b"proxy-authorization":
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
    """CONNECT target "host:port" or "[v6]:port" -> (host, port). Raises ValueError."""
    m = re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]|[^\[\]:/\s]+):([0-9]{1,5})", target)
    if not m or not 0 < int(m.group(2)) < 65536:
        raise ValueError("bad CONNECT target")
    return m.group(1).strip("[]"), int(m.group(2))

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
    """End a request before connecting: (log result, bytes to send back)."""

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

async def read_http(ip, first, cr):
    """-> (host, port, target, rewritten head or None for CONNECT, log suffix)."""
    bad = Refuse("400", http_error("400 Bad Request"))
    try:
        head = first + await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 15)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        raise bad from None
    who = ""
    if auth_required(ip):
        user = basic_user(head)
        if user is None:
            raise Refuse("407", http_error(
                "407 Proxy Authentication Required",
                'Proxy-Authenticate: Basic realm="ipv6-proxy"\r\n'
                "Content-Length: 0\r\nConnection: close\r\n"))
        who = f" user={user}"
    line = head.split(b"\r\n", 1)[0].decode("latin1").split()
    if line[:2] == ["GET", "/health"]:
        body = json.dumps(health()).encode()
        raise Refuse("health", http_error(
            "200 OK", f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                      "Connection: close\r\n") + body)
    try:
        if len(line) >= 2 and line[0].upper() == "CONNECT":
            host, port = parse_connect(line[1])
            return host, port, printable(line[1]), None, who
        host, port, newhead, target = parse_forward(head)
        return host, port, printable(target), newhead, who
    except ValueError:
        raise bad from None

async def read_socks(ip, cr, cw):
    """SOCKS5 (RFC 1928, 1929) after the version byte -> (host, port, log suffix)."""
    method = 2 if auth_required(ip) else 0
    offered = await cr.readexactly((await cr.readexactly(1))[0])
    if method not in offered:
        raise Refuse("407" if method else "400", b"\x05\xff")
    cw.write(bytes((5, method)))
    who = ""
    if method:
        version, length = await cr.readexactly(2)
        user = await cr.readexactly(length)
        password = await cr.readexactly((await cr.readexactly(1))[0])
        user, password = user.decode("latin1"), password.decode("latin1")
        if version != 1 or not check_password(user, password):
            raise Refuse("407", b"\x01\x01")
        cw.write(b"\x01\x00")
        who = f" user={user}"
    version, command, _, kind = await cr.readexactly(4)
    if version != 5:
        raise Refuse("400", socks_reply(1))
    if kind == 1:
        host = str(ipaddress.IPv4Address(await cr.readexactly(4)))
    elif kind == 4:
        host = str(ipaddress.IPv6Address(await cr.readexactly(16)))
    elif kind == 3:
        host = (await cr.readexactly((await cr.readexactly(1))[0])).decode("latin1")
        if not re.fullmatch(r"[^\s\x00-\x20\x7f-\xff/]+", host):
            raise Refuse("400", socks_reply(1))
    else:
        raise Refuse("400", socks_reply(8))
    port = int.from_bytes(await cr.readexactly(2), "big")
    if command != 1:            # only CONNECT: no BIND, no UDP
        raise Refuse("400", socks_reply(7))
    return host, port, who

async def handle(cr, cw):
    peer = cw.get_extra_info("peername")
    ip = peer[0].split("%")[0] if peer else "?"
    if not peer or not client_ok(ip):
        now = time.monotonic()
        if now - _reject_seen.get(ip, -1e9) >= REJECT_LOG_INTERVAL:
            _reject_seen[ip] = now
            log(f"{ip} - rejected client")
        await aclose(cw)
        return
    open_now = _clients.get(ip, 0)
    if ((MAX_PER_CLIENT and open_now >= MAX_PER_CLIENT)
            or (MAX_CONNECTIONS and sum(_clients.values()) >= MAX_CONNECTIONS)):
        log(f"{ip} - over connection limit")
        try:  # read what was sent, so closing does not reset the reply away
            await asyncio.wait_for(cr.read(65536), 1)
        except Exception:
            pass
        await send(cw, http_error("503 Service Unavailable"))
        await aclose(cw)
        return
    _clients[ip] = open_now + 1
    try:
        await session(cr, cw, ip)
    finally:
        _clients[ip] -= 1
        if not _clients[ip]:
            del _clients[ip]

async def session(cr, cw, ip):
    keepalive(cw)
    t0 = time.monotonic()
    target, fam, result, uw, who = "?", "-", "ok", None, ""
    socks = False
    counts = [0, 0]  # [client->upstream, upstream->client]
    try:
        try:
            first = await asyncio.wait_for(cr.readexactly(1), 15)
            socks = first == b"\x05"
            if socks:
                host, port, who = await asyncio.wait_for(read_socks(ip, cr, cw), 15)
                target, newhead = printable(f"socks5://{host}:{port}"), None
            else:
                host, port, target, newhead, who = await read_http(ip, first, cr)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            raise Refuse("400", socks_reply(1) if socks else http_error("400 Bad Request")) from None
        if not port_ok(port):
            raise PermissionError(f"port {port} not allowed")
        ur, uw, fam = await dial(host, port)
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
            result = "idle"
    except asyncio.CancelledError:
        result = "stopped"  # shutdown: end quietly, the finally block logs and closes
    except Refuse as e:
        result, data = e.args
        await send(cw, data)
    except PermissionError:
        result = "403"
        await send(cw, socks_reply(2) if socks else http_error("403 Forbidden"))
    except Exception as e:
        result = f"502 {e!r}"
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
            log(f"{ip} {target} {fam} tx={counts[0]} rx={counts[1]} "
                f"{time.monotonic() - t0:.1f}s{who} {result}")
        await aclose(uw)
        await aclose(cw)

async def serve():
    active = set()

    async def client(cr, cw):
        task = asyncio.current_task()
        active.add(task)
        try:
            await handle(cr, cw)
        finally:
            active.discard(task)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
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

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ipv6-connect-proxy.py",
        description="IPv6-first HTTP and SOCKS5 proxy. Settings are environment variables: PROXY_BIND, "
                    "PROXY_PORT, ALLOWED_CLIENTS, ALLOWED_DESTINATIONS, NAT64_PREFIXES, "
                    "DIAL_TIMEOUT, V4_TIMEOUT, V4_DOWN_TTL, NAT64_TIMEOUT, NAT64_DOWN_TTL, "
                    "SHUTDOWN_GRACE, ALLOWED_PORTS, MAX_CONNECTIONS, MAX_PER_CLIENT, IDLE_TIMEOUT, "
                    "PROXY_AUTH, PROXY_AUTH_EXEMPT, PROXY_BIND6. See ipv6-proxy.conf.example.")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--check-config", action="store_true",
                        help="validate the settings and exit")
    parser.add_argument("--local-proxy-url", action="store_true",
                        help="print the proxy URL for programs on this host and exit")
    args = parser.parse_args(argv)
    try:
        configure(os.environ)
    except ConfigError as e:
        for message in e.args:
            print(message, file=sys.stderr)
        sys.exit(1)
    if args.local_proxy_url:
        print(local_proxy_url())
    elif not args.check_config:
        asyncio.run(serve())

if __name__ == "__main__":
    main()
