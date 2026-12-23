# Architecture

[background.md](background.md) explains the problem this solves. This document explains how the parts work.

## Components

```mermaid
flowchart LR
    CONF["~/.config/ipv6-proxy.conf"]
    subgraph control [Control]
        CLI["Ansible playbook"]
    end
    subgraph data [Traffic]
        PROXY["ipv6-connect-proxy.service<br/>ipv6-connect-proxy.py"]
        SESSION["Shells and new user services"]
        SVC["Services in PROXY_SERVICES"]
    end
    CONF --> CLI
    CONF --> PROXY
    CLI -- "starts and stops" --> PROXY
    CLI -- "sets proxy variables" --> SESSION
    CLI -- "writes drop-ins, restarts" --> SVC
    SESSION --> PROXY
    SVC --> PROXY
    PROXY --> NET((Internet))
    PROXY -- "one JSON line per connection" --> LOG[("access.log, a new file each day")]
    PROM[Prometheus] -- "GET /metrics" --> PROXY
```

The proxy does not need the playbook or systemd. It reads its settings from environment variables.

## Choosing a route

The proxy resolves the host name, removes refused addresses, and tries the rest with IPv6 first.

```mermaid
flowchart LR
    R[Request for a host] --> PORT{"Port in ALLOWED_PORTS?"}
    PORT -- no --> E403
    PORT -- yes --> DNS[Resolve host name]
    DNS --> BL{"Address allowed?"}
    BL -- "no address allowed" --> E403[403 Forbidden]
    BL -- yes --> V6{"Direct IPv6 connects?<br/>10 s limit"}
    V6 -- yes --> OK6[Route: v6]
    V6 -- "no, or no IPv6 address" --> DOWN{"IPv4 marked down?"}
    DOWN -- yes --> N64
    DOWN -- no --> V4{"Direct IPv4 connects?<br/>3 s limit"}
    V4 -- yes --> OK4[Route: v4]
    V4 -- "timeout or unreachable" --> MARK[Mark IPv4 down for 60 s] --> N64
    V4 -- "other error, such as refused" --> E502[502 Bad Gateway]
    N64{"A NAT64 gateway connects?<br/>5 s limit each"}
    N64 -- yes --> OKN[Route: nat64]
    N64 -- no --> E502
```

- Marking IPv4 as down avoids a 3 second wait on every request during an outage.
- A NAT64 gateway that times out or is unreachable is also skipped for 60 seconds.
- At most two IPv4 addresses per host are tried through NAT64.
- The times are defaults. See [Configuration](../README.md#configuration).

### NAT64 addresses

A NAT64 gateway owns a `/96` IPv6 prefix. The proxy puts the site's IPv4 address in the last 32 bits:

```text
gateway prefix   2001:67c:2960:6464::/96
IPv4 address     140.82.112.3            (hex 8c.52.70.03)
connect to       2001:67c:2960:6464::8c52:7003
```

## Request handling

The [README](../README.md#sequence-diagrams) shows each kind of request step by step, and also turning the proxy on.

HTTPS content stays encrypted between the client and the site. For plain `http://`, the proxy rewrites the request line and removes proxy headers, then forwards one request per connection. Plain HTTP content is visible to the proxy and to the NAT64 gateway.

## Turning on and off

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Off
    Off --> On: start
    On --> Off: stop
```

| State | Proxy | Proxy variables and service drop-ins |
| --- | --- | --- |
| Off | stopped | removed |
| On | running | set |

`global-on` is a smaller mode: it runs the proxy and sets the session variables, without service drop-ins.

## Access control

```mermaid
flowchart LR
    C[Client] --> K{"IP in BLOCKED_CLIENTS?"}
    K -- yes --> DROP[Dropped, nothing sent]
    K -- no --> A{"IP in ALLOWED_CLIENTS?"}
    A -- no --> X[Connection closed]
    A -- yes --> L{"Under the<br/>connection limits?"}
    L -- no --> R503[503]
    L -- yes --> P{"Password needed<br/>and valid?"}
    P -- "needed, not valid" --> R407[407]
    P -- "valid or not needed" --> Q{"Port allowed?"}
    Q -- no --> F
    Q -- yes --> B{"Destination global, or in<br/>ALLOWED_DESTINATIONS?"}
    B -- no --> F[403 Forbidden]
    B -- yes --> O[Connect]
```

The password step applies only when `PROXY_AUTH` is set. A private IPv4 address wrapped in a NAT64 address is judged by the IPv4 address. See [SECURITY.md](../SECURITY.md).

## Protocols and limits

One port serves HTTP `CONNECT`, plain HTTP, SOCKS5 and `GET /health`; the first byte tells SOCKS5 apart. A silent connection is closed after `IDLE_TIMEOUT`. When stopped, the proxy refuses new connections and gives open ones `SHUTDOWN_GRACE` seconds. With `auto` in `NAT64_PREFIXES` the proxy looks up `ipv4only.arpa` and tries the network's own gateway first.

## Log file and metrics

Each finished connection produces one record. From it the proxy updates the counters behind `/metrics` and, with `LOG_FILE` set, appends one line to the file. A fault while writing is reported once on stdout and does not affect traffic. See [README](../README.md#log-file).

## Files created at run time

Paths are for user mode. With `system=true` they are under `/etc`, `/run` and `/var/log/ipv6-proxy`.

| Path | Purpose | Removed by |
| --- | --- | --- |
| `~/.config/environment.d/90-ipv6-proxy.conf` | Proxy variables for new login sessions | `stop`, `global-off` |
| `~/.config/ipv6-proxy.env` | Same variables, for loading into a shell | `stop`, `global-off` |
| `~/.config/systemd/user/NAME.service.d/ipv6-proxy.conf` | Drop-in for each routed service | `stop` |
| `~/.local/state/ipv6-proxy/access.log` and `access.log.DATE` | JSON log, with `LOG_FILE` | `LOG_KEEP_DAYS` |
