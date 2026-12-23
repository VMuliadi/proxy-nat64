#!/usr/bin/env python3
"""IPv6-first HTTP proxy for hosts whose IPv4 WAN is down.
Handles https:// via CONNECT tunnels and plain http:// by forwarding absolute-form
requests (HTTP/1.x, one request per connection, Connection: close, bodies piped
through unparsed).
Outbound traffic leaves over IPv6; IPv4 is only a short-timeout fallback and is remembered as down for V4_DOWN_TTL seconds
after a network-unreachable/timeout error. While IPv4 is down, IPv4 destinations
are reached through the public NAT64 gateways in NAT64_PREFIXES. The log route
field is v6, v4 or nat64.
Listens on IPv4 only (PROXY_BIND, default 127.0.0.1; IPv6 binds are refused
because IPv6 addresses are usually public). Accepts clients only from
ALLOWED_CLIENTS. Refuses non-global destinations except ALLOWED_DESTINATIONS.
Logs one line per tunnel to stdout. All settings are environment variables."""
import argparse
import asyncio
import base64
import binascii
import errno
import hashlib
import hmac
import ipaddress
import os
import re
import signal
import socket
import sys
import time
from urllib.parse import quote, urlsplit

VERSION = "0.3.0"

REJECT_LOG_INTERVAL = 60  # log a rejected client at most once per this many s
NAT64_MAX_ADDRS = 2       # IPv4 addresses per host to try through NAT64

DEFAULT_CLIENTS = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
# Third-party public NAT64 gateways.
DEFAULT_NAT64 = "2001:67c:2960:6464::/96,2a01:4f9:c010:3f02:64::/96"
DEFAULT_PORTS = "80,443"
DEFAULT_AUTH_EXEMPT = "127.0.0.0/8,::1/128"
# Printable ASCII without space, quotes, backslash and comma.
_CRED_CHARS = re.compile(r"[!#-&(-+\--\[\]-~]+")


# Set by configure().
LISTEN = ALLOWED_CLIENTS = ALLOWED_DESTINATIONS = NAT64_PREFIXES = None
DIAL_TIMEOUT = V4_TIMEOUT = V4_DOWN_TTL = NAT64_TIMEOUT = NAT64_DOWN_TTL = SHUTDOWN_GRACE = None
ALLOWED_PORTS = MAX_CONNECTIONS = MAX_PER_CLIENT = IDLE_TIMEOUT = None
PROXY_AUTH = PROXY_AUTH_EXEMPT = None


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

    def networks(name, default):
        try:
            return [ipaddress.ip_network(n.strip())
                    for n in env.get(name, default).split(",") if n.strip()]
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
    values["NAT64_PREFIXES"] = networks("NAT64_PREFIXES", DEFAULT_NAT64)  # empty disables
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
    return not a.is_global or a.is_multicast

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
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 60)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 15)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 4)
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
        for prefix in NAT64_PREFIXES:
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

async def reply(cw, status, headers=""):
    try:
        cw.write(f"HTTP/1.1 {status}\r\n{headers}\r\n".encode())
        await cw.drain()
    except Exception:
        pass

def printable(text):
    """Client-supplied text made safe for one log line."""
    return "".join(c if c.isprintable() else "?" for c in text).replace(" tx=", " tx?")[:300]

async def handle(cr, cw):
    peer = cw.get_extra_info("peername")
    ip = peer[0] if peer else "?"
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
        await reply(cw, "503 Service Unavailable")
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
    counts = [0, 0]  # [client->upstream, upstream->client]
    try:
        try:
            head = await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 15)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            result = "400"
            await reply(cw, "400 Bad Request")
            return
        if auth_required(ip):
            user = basic_user(head)
            if user is None:
                result = "407"
                await reply(cw, "407 Proxy Authentication Required",
                            'Proxy-Authenticate: Basic realm="ipv6-proxy"\r\n'
                            "Content-Length: 0\r\nConnection: close\r\n")
                return
            who = f" user={user}"
        line = head.split(b"\r\n", 1)[0].decode("latin1").split()
        tunnel = len(line) >= 2 and line[0].upper() == "CONNECT"
        try:
            if tunnel:
                target = printable(line[1])
                host, port = parse_connect(line[1])
            else:
                host, port, newhead, target = parse_forward(head)
                target = printable(target)
        except ValueError:
            result = "400"
            await reply(cw, "400 Bad Request")
            return
        if not port_ok(port):
            raise PermissionError(f"port {port} not allowed")
        ur, uw, fam = await dial(host, port)
        keepalive(uw)
        if tunnel:
            cw.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await cw.drain()
        else:
            uw.write(newhead)
            await uw.drain()
            counts[0] += len(newhead)
        if not await relay(cr, cw, ur, uw, counts):
            result = "idle"
    except asyncio.CancelledError:
        result = "stopped"  # shutdown: end quietly, the finally block logs and closes
    except PermissionError:
        result = "403"
        await reply(cw, "403 Forbidden")
    except Exception as e:
        result = f"502 {e!r}"
        await reply(cw, "502 Bad Gateway")
    finally:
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
    srv = await asyncio.start_server(client, *LISTEN, family=socket.AF_INET)
    log(f"ipv6-connect-proxy {VERSION} listening on {LISTEN}")
    await stop.wait()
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
        description="IPv6-first HTTP proxy. Settings are environment variables: PROXY_BIND, "
                    "PROXY_PORT, ALLOWED_CLIENTS, ALLOWED_DESTINATIONS, NAT64_PREFIXES, "
                    "DIAL_TIMEOUT, V4_TIMEOUT, V4_DOWN_TTL, NAT64_TIMEOUT, NAT64_DOWN_TTL, "
                    "SHUTDOWN_GRACE, ALLOWED_PORTS, MAX_CONNECTIONS, MAX_PER_CLIENT, IDLE_TIMEOUT, "
                    "PROXY_AUTH, PROXY_AUTH_EXEMPT. See ipv6-proxy.conf.example.")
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
