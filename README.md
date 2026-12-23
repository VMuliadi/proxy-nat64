# ipv6-proxy

IPv6-first HTTP and SOCKS5 proxy for a Linux host whose IPv4 WAN is down, plus a script that an Ansible playbook that installs it and switches it on and off through systemd units.

Clients that only speak IPv4, or that need IPv4-only sites, connect to the proxy. It dials out over IPv6, falls back to IPv4, and reaches IPv4-only destinations through public NAT64 gateways while IPv4 is down.

## Contents

| File | Purpose |
| --- | --- |
| `ipv6-connect-proxy.py` | The proxy. Python 3 standard library only. |
| `ansible/` | Playbook: install, uninstall, start, stop, status, client lists. |
| `ipv6-proxy.conf.example` | All settings with their defaults. |
| `systemd/ipv6-connect-proxy.service` | User unit that runs the proxy. |
| `systemd/system/` | Units for system-wide mode. |
| `contrib/macos/` | `launchd` sample. |
| `tests/`, `Makefile` | `make test`, `make lint`, `make install`. |

## How it works

Details: [architecture](docs/architecture.md), [sequence diagrams](#sequence-diagrams). Why this exists: [background](docs/background.md).

For each request the proxy resolves the host and tries, in order:

1. **`v6`**: direct IPv6, 10 s connect timeout.
2. **`v4`**: direct IPv4, 3 s timeout. After a timeout or unreachable error, IPv4 is skipped for 60 s.
3. **`nat64`**: for IPv4 addresses that could not be reached directly, each gateway in `NAT64_PREFIXES`, 5 s timeout. A failed gateway is skipped for 60 s.

`https://` uses `CONNECT` tunnels. Plain `http://` requests are forwarded, one request per connection. SOCKS5 `CONNECT` works on the same port; SOCKS UDP and `BIND` do not.

Each connection logs one line to stdout with the client, target, route, byte counts, duration and result. It can also write a [JSON log file](#log-file) and serve [Prometheus metrics](#prometheus-metrics).

### Sequence diagrams

Step-by-step view of the main situations.

#### 1. HTTPS site with IPv6

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant D as DNS resolver
    participant S as Site with IPv6
    C->>P: CONNECT site:443
    P->>P: Check client IP against ALLOWED_CLIENTS
    P->>D: Resolve site
    D-->>P: IPv6 and IPv4 addresses
    P->>P: Check that the address is allowed
    P->>S: Connect over IPv6
    S-->>P: Connected
    P-->>C: 200 Connection Established
    C->>S: Encrypted request, passed through unread
    S-->>C: Encrypted response
    P->>P: Log route v6, bytes and time
```

#### 2. IPv4-only site while IPv4 is down

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant G as NAT64 gateway
    participant S as IPv4-only site
    C->>P: CONNECT site:443
    P->>P: Resolve site, only IPv4 addresses found
    alt IPv4 not yet marked down
        P--xS: Connect over IPv4, times out after 3 s
        P->>P: Mark IPv4 down for 60 s
    else IPv4 marked down
        P->>P: Skip direct IPv4
    end
    P->>P: Combine gateway prefix and IPv4 address
    P->>G: Connect over IPv6
    alt Gateway works
        G->>S: Connect over IPv4
        S-->>G: Connected
        G-->>P: Connected
        P-->>C: 200 Connection Established
        C->>S: Encrypted request, through proxy and gateway
        S-->>C: Encrypted response
    else Every gateway fails
        P-->>C: 502 Bad Gateway
    end
```

#### 3. Plain HTTP request

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant S as Site
    C->>P: GET http://site/page
    P->>P: Rewrite to GET /page, remove proxy headers
    P->>S: Connect by v6, v4 or nat64
    P->>S: GET /page with Connection: close
    S-->>P: Response
    P-->>C: Response
    P->>P: Close connection and log
```

#### 4. Refused requests

```mermaid
sequenceDiagram
    autonumber
    participant U as Unknown client
    participant C as Allowed client
    participant P as Proxy
    U->>P: Connect
    P--xU: Close connection, no response
    C->>P: CONNECT 192.168.0.1:443
    P->>P: Destination is private and not in ALLOWED_DESTINATIONS
    P-->>C: 403 Forbidden
```

#### 5. Turning the proxy on

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant X as Ansible playbook
    participant M as systemd user manager
    participant P as Proxy service
    participant V as Services in PROXY_SERVICES
    U->>X: cmd=start
    X->>X: Read ipv6-proxy.conf
    X->>X: Write a drop-in for each service
    X->>M: Reload units
    X->>M: Enable and restart proxy
    M->>P: Start
    X->>M: Set proxy variables for the session
    X->>M: Restart listed services
    M->>V: Restart with proxy variables
    V->>P: Outbound traffic now uses the proxy
    X-->>U: Result of each restart
```

#### 6. LAN client with a password

```mermaid
sequenceDiagram
    autonumber
    participant C as LAN client
    participant P as Proxy
    participant S as Site
    C->>P: CONNECT site:443
    P-->>C: 407, Basic authentication required
    C->>P: CONNECT site:443 with Proxy-Authorization
    P->>P: Compare with PROXY_AUTH
    P->>S: Connect by v6, v4 or nat64
    P-->>C: 200 Connection Established
```

#### 7. SOCKS5

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant S as Site
    C->>P: Version 5, offered methods
    P-->>C: Chosen method
    opt Password needed
        C->>P: User name and password
        P-->>C: Accepted or refused
    end
    C->>P: CONNECT host and port
    P->>P: Same port and destination rules as HTTP
    P->>S: Connect by v6, v4 or nat64
    P-->>C: Success or error code
    C->>S: Data, passed through unread
```

## Requirements

- Linux with systemd user services
- Python 3.8 or later
- `ansible-core` 2.16 or later, for the playbook
- `bash`, `curl`, and `ss` (iproute2)
- Working IPv6 connectivity

### Dependencies

No Python libraries to install: the proxy uses only the standard library.

Install the system packages:

```bash
# Debian, Ubuntu, Raspberry Pi OS
sudo apt install python3 curl iproute2 make ansible-core

# Fedora
sudo dnf install python3 curl iproute make ansible-core
```

For development only, `make lint` and `make test` need the pinned tools in `requirements-dev.txt`:

```bash
python3 -m venv ~/.venvs/ipv6-proxy
. ~/.venvs/ipv6-proxy/bin/activate
pip install -r requirements-dev.txt
```

`make test-proxy` runs the tests of the proxy alone and needs only Python.

Without systemd only the proxy itself runs: see [without systemd](docs/without-systemd.md).

## Install

Run all commands from the root of this repository.

```bash
ansible-playbook ansible/ipv6-proxy.yml -e cmd=install
```

See [INSTALL.md](INSTALL.md) for LAN access, verification, upgrade, uninstall and troubleshooting.

## Usage

The playbook runs on this host only. Choose what it does with `-e cmd=COMMAND`:

```bash
ansible-playbook ansible/ipv6-proxy.yml -e cmd=start
ansible-playbook ansible/ipv6-proxy.yml -e cmd=status
ansible-playbook ansible/ipv6-proxy.yml -e cmd=stop
```

| `cmd` | Effect |
| --- | --- |
| `install` | Copy the proxy and its unit, and create the settings file if there is none. |
| `uninstall` | Stop, then remove the proxy and its unit. Keeps the settings and log files. |
| `start`, `on` (default) | Start the proxy, set the user-wide proxy variables, and route `PROXY_SERVICES` through the proxy. Restarts those services. |
| `stop`, `off` | Undo `start`. Refuses while IPv4 is still down unless `-e force=true`. Restarts the routed services. |
| `status` | Show state and test connectivity. |
| `global-on` | Start the proxy and set the user-wide proxy variables. Does not touch services. |
| `global-off` | Remove the user-wide proxy variables. The proxy keeps running. |
| `lan-on` | Listen on `0.0.0.0`, for clients in `ALLOWED_CLIENTS`. Refuses without `PROXY_AUTH` unless `-e no_auth=true`. |
| `lan-off` | Listen on `127.0.0.1` only. |
| `block`, `unblock`, `allow`, `disallow` | With `-e address=ADDRESS`: edit the client lists and apply them. |
| `clients` | Show both lists. |
| `check-config` | Validate the settings file. |

Add `-e system=true --become` for system services.

Existing shells keep their old environment. To load the proxy variables into one:

```bash
. ~/.config/ipv6-proxy.env
```

To test the proxy directly:

```bash
curl -x http://127.0.0.1:18118 https://www.google.com/ -o /dev/null -w '%{http_code}\n'
```

### Routing services

To route systemd user services through the proxy, list them in `~/.config/ipv6-proxy.conf` and run `ansible-playbook ansible/ipv6-proxy.yml -e cmd=start`:

```sh
PROXY_SERVICES="my-bot sync-agent"
```

Each service gets a temporary drop-in with the standard proxy variables. `off` removes it. If a program ignores `HTTPS_PROXY` but has its own proxy variable, name that variable in `PROXY_SERVICE_VARS`:

```sh
PROXY_SERVICE_VARS="MYBOT_PROXY_URL"
```

### Client lists

`ALLOWED_CLIENTS` is the whitelist and `BLOCKED_CLIENTS` the blacklist. The blacklist always wins. A blocked client is dropped at once: nothing is read and nothing is sent back.

```bash
ansible-playbook ansible/ipv6-proxy.yml -e cmd=block -e address=192.168.1.50       # or a network: 192.168.1.0/24
ansible-playbook ansible/ipv6-proxy.yml -e cmd=unblock -e address=192.168.1.50
ansible-playbook ansible/ipv6-proxy.yml -e cmd=allow -e address=203.0.113.0/24
ansible-playbook ansible/ipv6-proxy.yml -e cmd=disallow -e address=203.0.113.0/24
ansible-playbook ansible/ipv6-proxy.yml -e cmd=clients
```

These edit the settings file and reload the proxy, without a restart. Open connections from a client that is no longer let in are closed; others continue. The commands refuse to block this host or to empty the whitelist.

After editing the file by hand, apply the lists with `systemctl --user reload ipv6-connect-proxy.service`.

The lists match IP addresses. A device that changes its address gets past a block: block its whole range, or use a password. Blocking destination sites is not supported.

### Password

Off by default. To require one from LAN clients:

```sh
PROXY_AUTH=alice:a-long-random-password
```

Then `chmod 600 ~/.config/ipv6-proxy.conf`, run `ansible-playbook ansible/ipv6-proxy.yml -e cmd=start`, and use `http://alice:PASSWORD@HOST:18118` on the client. Programs on the host itself need no password (`PROXY_AUTH_EXEMPT`).

### SOCKS5 and health

```bash
curl -x socks5h://127.0.0.1:18118 https://www.google.com/     # the proxy resolves the name
ssh -o ProxyCommand='nc -X 5 -x 127.0.0.1:18118 %h %p' user@host   # needs ALLOWED_PORTS to include 22
curl --noproxy '*' http://127.0.0.1:18118/health
```

`/health` returns the version, open connections, counts per route and the state of each NAT64 gateway, as JSON.

### Monitoring on or off

The log file and Prometheus metrics are on by default. Choose at install or start:

```bash
ansible-playbook ansible/ipv6-proxy.yml -e cmd=install -e monitoring=false   # off
ansible-playbook ansible/ipv6-proxy.yml -e cmd=start -e monitoring=true      # on again
```

The choice is saved as `MONITORING=0` or `1` in the settings file. Without the variable, the setting stays as it is. Off means no log file and `404` on `/metrics`; `/health` and the log lines on stdout stay.

### Log file

With `LOG_FILE=access.log` (on in the example settings) the proxy writes one JSON object per connection to `~/.local/state/ipv6-proxy/access.log`, or `/var/log/ipv6-proxy/access.log` with `system=true`. It starts a new file each day, names old ones `access.log.YYYY-MM-DD` and keeps 14 (`LOG_KEEP_DAYS`).

```json
{"time":"2026-12-23T10:15:02+07:00","client":"192.168.1.50","protocol":"connect","host":"github.com","port":443,"route":"nat64","result":"ok","status":200,"sent":1907,"received":543914,"connect_ms":412,"duration_ms":3120}
```

`result` is one of `ok`, `idle`, `stopped`, `bad_request`, `port_refused`, `destination_refused`, `auth_failed`, `upstream_failed`, `over_limit`, `client_rejected` or `client_blocked`. `status` is the matching HTTP code (`0` for a rejected or blocked client). Those two are written at most once a minute per address. A connection is written when it ends.

```bash
# failed connections today, per client and reason
jq -r 'select(.result!="ok") | "\(.client) \(.result)"' ~/.local/state/ipv6-proxy/access.log | sort | uniq -c
```

The sandboxed service can only write in that folder. For a `LOG_FILE` elsewhere, add `ReadWritePaths=` with `systemctl --user edit ipv6-connect-proxy.service`.

### Prometheus metrics

`GET /metrics` on the proxy port. The scraper must be in `ALLOWED_CLIENTS`, so a Prometheus on another machine needs `cmd=lan-on`, and a login with `PROXY_AUTH`.

```yaml
scrape_configs:
  - job_name: ipv6-proxy
    static_configs:
      - targets: ["127.0.0.1:18118"]
    # only if PROXY_AUTH is set and the scraper is not exempt
    # basic_auth:
    #   username: alice
    #   password: a-long-random-password
```

| Metric (prefix `ipv6_proxy_`) | Labels | Meaning |
| --- | --- | --- |
| `connections_total` | `client`, `route`, `result`, `status` | Finished connections |
| `bytes_total` | `client`, `direction` | Bytes, counted when a connection ends |
| `connect_seconds` | `route` | Histogram of time to reach the destination |
| `connection_duration_seconds` | | Histogram of connection length |
| `open_connections` | | Open now |
| `rejected_clients_total` | | Connections from clients not allowed |
| `blocked_clients_total` | | Connections dropped for `BLOCKED_CLIENTS` |
| `ipv4_down`, `nat64_gateway_up` | `prefix` on the second | Route state |
| `start_time_seconds`, `info` | `version` on the second | Start time and version |

Success rate over five minutes:

```promql
sum(rate(ipv6_proxy_connections_total{result="ok"}[5m])) / sum(rate(ipv6_proxy_connections_total[5m]))
```

The first 256 client addresses get their own `client` label (`METRICS_MAX_CLIENTS`); later ones count as `other`. Counts reset when the proxy restarts.

### System-wide mode

```bash
sudo make install-system
sudo ansible-playbook ansible/ipv6-proxy.yml -e cmd=start -e system=true
```

This uses `/etc/ipv6-proxy.conf` and system units, and routes system services in `PROXY_SERVICES`. The proxy runs under a temporary unprivileged account. System mode has not been tested on a real system, only with stand-ins.

## Configuration

Settings are read from `~/.config/ipv6-proxy.conf` (`/etc/ipv6-proxy.conf` with `system=true`). All are optional. [ipv6-proxy.conf.example](ipv6-proxy.conf.example) lists them with their defaults.

| Setting | Default | Meaning |
| --- | --- | --- |
| `PROXY_BIND` | `127.0.0.1` | IPv4 listen address. IPv6 addresses are refused. Set by `cmd=lan-on` and `lan-off`. |
| `PROXY_PORT` | `18118` | Listen port. |
| `PROXY_BIND6` | none | Also listen on this IPv6 address. |
| `PROXY_AUTH` | none | `user:password` pairs. Empty turns authentication off. |
| `PROXY_AUTH_EXEMPT` | loopback | Clients that need no password. |
| `ALLOWED_PORTS` | `80,443` | Destination ports, ranges, or `*`. |
| `MAX_CONNECTIONS`, `MAX_PER_CLIENT` | `512`, `128` | Connection limits. `0` disables. |
| `IDLE_TIMEOUT` | `600` | Seconds of silence before a connection is closed. `0` disables. |
| `MONITORING` | `1` | `0` turns off `/metrics` and the log file. |
| `LOG_FILE` | none | JSON log file. A plain name goes in the log folder. |
| `LOG_KEEP_DAYS` | `14` | Old daily files kept. `0` keeps all. |
| `METRICS_MAX_CLIENTS` | `256` | Client addresses with their own metrics label. |
| `SHUTDOWN_GRACE` | `10` | Seconds open connections get when the proxy stops. |
| `ALLOWED_CLIENTS` | loopback, RFC 1918 ranges, `100.64.0.0/10` | Networks that may use the proxy. |
| `BLOCKED_CLIENTS` | none | Clients dropped at once, even if allowed. |
| `ALLOWED_DESTINATIONS` | none | Non-global networks that clients may reach through the proxy. |
| `NAT64_PREFIXES` | two public gateways | Comma-separated `/96` gateways, tried in order. Empty disables NAT64. The word `auto` adds the network's own gateway, found through DNS64. |
| `DIAL_TIMEOUT`, `V4_TIMEOUT`, `NAT64_TIMEOUT` | `10`, `3`, `5` | Connect timeouts in seconds. |
| `V4_DOWN_TTL`, `NAT64_DOWN_TTL` | `60`, `60` | Seconds to skip a failed route. |
| `PROXY_SERVICES` | none | systemd user services to route through the proxy. |
| `PROXY_SERVICE_VARS` | none | Extra variables set to the proxy URL in those services. |
| `NO_PROXY_LIST` | local and private ranges | Destinations that bypass the proxy. |
| `CHECK_URL` | `https://www.google.com/` | Reachability test. Must work over IPv4 and IPv6. |
| `CHECK_URL_V4ONLY` | `https://github.com/` | IPv4-only site tested by `status`. |

Run `ansible-playbook ansible/ipv6-proxy.yml -e cmd=start` again after a change. The proxy itself reads its settings from the environment, so it also runs without systemd:

```bash
PROXY_PORT=8080 python3 ipv6-connect-proxy.py
```

## Security

- Clients are limited by IP address. A password is optional and travels unencrypted.
- Only destination ports 80 and 443 are allowed unless you change `ALLOWED_PORTS`.
- It listens on the local host only until you run `cmd=lan-on`, which needs a password or `-e no_auth=true`.
- Private, loopback, link-local, CGNAT (`100.64.0.0/10`) and other non-global destinations are refused with `403`, unless listed in `ALLOWED_DESTINATIONS`.
- The default NAT64 gateways are run by third parties. They can see destination addresses and any unencrypted traffic sent through them. Set `NAT64_PREFIXES` to empty, or to your own gateway, to avoid this.

See [SECURITY.md](SECURITY.md) for limits and how to report a problem.

## License

[MIT](LICENSE)
