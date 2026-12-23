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
import asyncio
import errno
import ipaddress
import os
import socket
import sys
import time
from urllib.parse import urlsplit

def env_num(name, default):
    v = os.environ.get(name, "").strip()
    try:
        return float(v) if v else default
    except ValueError:
        sys.exit(f"{name}: not a number: {v!r}")

def env_nets(name, default):
    try:
        return [ipaddress.ip_network(n.strip())
                for n in os.environ.get(name, default).split(",") if n.strip()]
    except ValueError as e:
        sys.exit(f"{name}: {e}")

DIAL_TIMEOUT = env_num("DIAL_TIMEOUT", 10)      # IPv6 connect timeout (s)
V4_TIMEOUT = env_num("V4_TIMEOUT", 3)           # IPv4 fallback connect timeout (s)
V4_DOWN_TTL = env_num("V4_DOWN_TTL", 60)        # skip IPv4 for this long after an unreachable/timeout (s)
REJECT_LOG_INTERVAL = 60  # log a rejected client at most once per this many s
NAT64_TIMEOUT = env_num("NAT64_TIMEOUT", 5)     # connect timeout per NAT64 gateway (s)
NAT64_DOWN_TTL = env_num("NAT64_DOWN_TTL", 60)  # skip a gateway for this long after an unreachable/timeout (s)
NAT64_MAX_ADDRS = 2       # IPv4 addresses per host to try through NAT64

LISTEN = (os.environ.get("PROXY_BIND") or "127.0.0.1", int(env_num("PROXY_PORT", 18118)))
ALLOWED_CLIENTS = env_nets(
    "ALLOWED_CLIENTS",
    "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10")
# Non-global networks that clients may reach through the proxy. Empty: none.
ALLOWED_DESTINATIONS = env_nets("ALLOWED_DESTINATIONS", "")

# Public NAT64 gateways (/96), tried in order for IPv4 destinations while IPv4 is down.
# Empty disables. The defaults are third-party gateways.
NAT64_PREFIXES = env_nets(
    "NAT64_PREFIXES",
    "2001:67c:2960:6464::/96,2a01:4f9:c010:3f02:64::/96")
for _n in NAT64_PREFIXES:
    if _n.version != 6 or _n.prefixlen != 96:
        sys.exit(f"NAT64_PREFIXES: {_n} is not an IPv6 /96")

_v4_down_until = 0.0
_nat64_down = {}          # prefix -> monotonic time until which it is skipped
_reject_seen = {}

def log(msg):
    print(msg, flush=True)

def client_ok(ip):
    a = ipaddress.ip_address(ip)
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return any(a in n for n in ALLOWED_CLIENTS)

def blocked(ip):
    a = ipaddress.ip_address(ip)
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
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

async def pipe(r, w, counts, idx):
    """Copy r -> w. On EOF half-close w (write_eof) and leave the other direction running."""
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
            counts[idx] += len(data)
        if w.can_write_eof():
            w.write_eof()
    except Exception:
        w.close()  # hard error: tear down so the opposite direction ends too

async def reply(cw, status):
    try:
        cw.write(f"HTTP/1.1 {status}\r\n\r\n".encode())
        await cw.drain()
    except Exception:
        pass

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
    keepalive(cw)
    t0 = time.monotonic()
    target, fam, result, uw = "?", "-", "ok", None
    counts = [0, 0]  # [client->upstream, upstream->client]
    try:
        try:
            head = await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 15)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            result = "400"
            await reply(cw, "400 Bad Request")
            return
        line = head.split(b"\r\n", 1)[0].decode("latin1").split()
        if len(line) >= 2 and line[0].upper() == "CONNECT":
            target = line[1]
            host, _, port = target.rpartition(":")
            host = host.strip("[]")
            ur, uw, fam = await dial(host, int(port))
            keepalive(uw)
            cw.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await cw.drain()
        else:
            try:
                host, port, newhead, target = parse_forward(head)
            except ValueError:
                result = "400"
                await reply(cw, "400 Bad Request")
                return
            ur, uw, fam = await dial(host, port)
            keepalive(uw)
            uw.write(newhead)
            await uw.drain()
            counts[0] += len(newhead)
        await asyncio.gather(pipe(cr, uw, counts, 0), pipe(ur, cw, counts, 1))
    except PermissionError:
        result = "403"
        await reply(cw, "403 Forbidden")
    except Exception as e:
        result = f"502 {e!r}"
        await reply(cw, "502 Bad Gateway")
    finally:
        log(f"{ip} {target} {fam} tx={counts[0]} rx={counts[1]} {time.monotonic() - t0:.1f}s {result}")
        await aclose(uw)
        await aclose(cw)

async def main():
    if ":" in LISTEN[0]:
        sys.exit("refusing IPv6 bind (IPv6 addresses are usually public)")
    srv = await asyncio.start_server(handle, *LISTEN, family=socket.AF_INET)
    log(f"ipv6-connect-proxy listening on {LISTEN}")
    async with srv:
        await srv.serve_forever()

if __name__ == "__main__":
    asyncio.run(main())
