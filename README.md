# ipv6-proxy

IPv6-first HTTP and SOCKS5 proxy for a Linux host whose IPv4 WAN is down, plus a script that switches it on and off through systemd units.

Clients that only speak IPv4, or that need IPv4-only sites, connect to the proxy. It dials out over IPv6, falls back to IPv4, and reaches IPv4-only destinations through public NAT64 gateways while IPv4 is down.

## Contents

| File | Purpose |
| --- | --- |
| `ipv6-connect-proxy.py` | The proxy. Python 3 standard library only. |
| `ipv6-proxy` | Bash control script: enable, disable, status, auto-revert, interactive menu. |
| `ipv6-proxy.conf.example` | All settings with their defaults. |
| `systemd/ipv6-connect-proxy.service` | User unit that runs the proxy. |
| `systemd/ipv6-proxy-watch.service`, `.timer` | Auto-revert check, every 5 minutes. |
| `systemd/system/` | Units for system-wide mode. |
| `contrib/macos/` | `launchd` sample. |
| `tests/`, `Makefile` | `make test`, `make lint`, `make install`. |

## How it works

Diagrams and details: [architecture](docs/architecture.md), [sequence diagrams](docs/sequence-diagrams.md). Why this exists: [background](docs/background.md).

For each request the proxy resolves the host and tries, in order:

1. **`v6`**: direct IPv6, 10 s connect timeout.
2. **`v4`**: direct IPv4, 3 s timeout. After a timeout or unreachable error, IPv4 is skipped for 60 s.
3. **`nat64`**: for IPv4 addresses that could not be reached directly, each gateway in `NAT64_PREFIXES`, 5 s timeout. A failed gateway is skipped for 60 s.

`https://` uses `CONNECT` tunnels. Plain `http://` requests are forwarded, one request per connection. SOCKS5 `CONNECT` works on the same port; SOCKS UDP and `BIND` do not.

Each connection logs one line to stdout with the client, target, route, byte counts, duration and result. It can also write a [JSON log file](#log-file) and serve [Prometheus metrics](#prometheus-metrics).

## Requirements

- Linux with systemd user services
- Python 3.8 or later
- `bash`, `curl`, and `ss` (iproute2)
- Working IPv6 connectivity

### Dependencies

No Python libraries to install: the proxy and its tests use only the standard library, so there is no `requirements.txt` and no `pip install` step.

Install the system packages:

```bash
# Debian, Ubuntu, Raspberry Pi OS
sudo apt install python3 curl iproute2 make

# Fedora
sudo dnf install python3 curl iproute make
```

For development only, `make lint` also needs `ruff` and `shellcheck`:

```bash
sudo apt install shellcheck pipx   # Fedora: sudo dnf install ShellCheck pipx
pipx install ruff
```

Without systemd only the proxy itself runs: see [without systemd](docs/without-systemd.md).

## Install

```bash
make install
```

The examples below assume `~/.local/bin` is in your `PATH`.

See [INSTALL.md](INSTALL.md) for LAN access, verification, upgrade, uninstall and troubleshooting.

## Usage

```bash
ipv6-proxy            # interactive menu in a terminal, otherwise same as 'on'
ipv6-proxy status
```

| Command | Effect |
| --- | --- |
| `on`, `-e`, `--enable` | Start the proxy and watch timer, set the user-wide proxy variables, and route `PROXY_SERVICES` through the proxy. Restarts those services. |
| `off [--force]` | Undo `on`. Refuses while IPv4 is still down unless `--force` is given. Restarts the routed services. |
| `-d`, `--disable` | Same as `off --force`. |
| `global-on` | Start the proxy and set the user-wide proxy variables. Does not touch services or start the watch timer. |
| `global-off` | Remove the user-wide proxy variables. The proxy keeps running. |
| `lan-on` | Listen on `0.0.0.0`, for clients in `ALLOWED_CLIENTS`. |
| `lan-off` | Listen on `127.0.0.1` only. |
| `block`, `unblock`, `allow`, `disallow` `ADDRESS` | Edit the client lists and apply them. |
| `clients` | Show both lists. |
| `check-config` | Validate the settings file. |
| `--system COMMAND` | As root: the same commands for system services. |
| `--help`, `--version` | Help and version. |
| `watch` | Run one auto-revert check. Normally run by the timer. |
| `status` | Show state and test connectivity. |
| `-i`, `--interactive` | Open the menu. |

Existing shells keep their old environment. To load the proxy variables into one:

```bash
. ~/.config/ipv6-proxy.env
```

To test the proxy directly:

```bash
curl -x http://127.0.0.1:18118 https://www.google.com/ -o /dev/null -w '%{http_code}\n'
```

### Routing services

To route systemd user services through the proxy, list them in `~/.config/ipv6-proxy.conf` and run `ipv6-proxy on`:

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
ipv6-proxy block 192.168.1.50       # or a network: 192.168.1.0/24
ipv6-proxy unblock 192.168.1.50
ipv6-proxy allow 203.0.113.0/24
ipv6-proxy disallow 203.0.113.0/24
ipv6-proxy clients
```

These edit the settings file and reload the proxy, without a restart. Open connections from a client that is no longer let in are closed; others continue. The commands refuse to block this host or to empty the whitelist.

After editing the file by hand, apply the lists with `systemctl --user reload ipv6-connect-proxy.service`.

The lists match IP addresses. A device that changes its address gets past a block: block its whole range, or use a password. Blocking destination sites is not supported.

### Password

Off by default. To require one from LAN clients:

```sh
PROXY_AUTH=alice:a-long-random-password
```

Then `chmod 600 ~/.config/ipv6-proxy.conf`, run `ipv6-proxy on`, and use `http://alice:PASSWORD@HOST:18118` on the client. Programs on the host itself need no password (`PROXY_AUTH_EXEMPT`).

### SOCKS5 and health

```bash
curl -x socks5h://127.0.0.1:18118 https://www.google.com/     # the proxy resolves the name
ssh -o ProxyCommand='nc -X 5 -x 127.0.0.1:18118 %h %p' user@host   # needs ALLOWED_PORTS to include 22
curl --noproxy '*' http://127.0.0.1:18118/health
```

`/health` returns the version, open connections, counts per route and the state of each NAT64 gateway, as JSON.

### Log file

With `LOG_FILE=access.log` (on in the example settings) the proxy writes one JSON object per connection to `~/.local/state/ipv6-proxy/access.log`, or `/var/log/ipv6-proxy/access.log` with `--system`. It starts a new file each day, names old ones `access.log.YYYY-MM-DD` and keeps 14 (`LOG_KEEP_DAYS`).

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

`GET /metrics` on the proxy port. The scraper must be in `ALLOWED_CLIENTS`, so a Prometheus on another machine needs `lan-on`.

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
sudo ipv6-proxy --system on
```

This uses `/etc/ipv6-proxy.conf` and system units, and routes system services in `PROXY_SERVICES`. The proxy runs under a temporary unprivileged account. System mode has not been tested on a real system, only with stand-ins.

### Auto-revert

After 3 consecutive checks with IPv4 up, the watch timer runs `off --force` and writes a report to `~/.local/state/ipv6-proxy/revert.log`. If a non-loopback client used the proxy in the last 24 hours, the proxy stays up until 24 hours pass without one. A manual `off` stops it immediately.

## Configuration

Settings are read from `~/.config/ipv6-proxy.conf` (`/etc/ipv6-proxy.conf` with `--system`). All are optional. [ipv6-proxy.conf.example](ipv6-proxy.conf.example) lists them with their defaults.

| Setting | Default | Meaning |
| --- | --- | --- |
| `PROXY_BIND` | `127.0.0.1` | IPv4 listen address. IPv6 addresses are refused. Set by `lan-on` and `lan-off`. |
| `PROXY_PORT` | `18118` | Listen port. |
| `PROXY_BIND6` | none | Also listen on this IPv6 address. |
| `PROXY_AUTH` | none | `user:password` pairs. Empty turns authentication off. |
| `PROXY_AUTH_EXEMPT` | loopback | Clients that need no password. |
| `ALLOWED_PORTS` | `80,443` | Destination ports, ranges, or `*`. |
| `MAX_CONNECTIONS`, `MAX_PER_CLIENT` | `512`, `128` | Connection limits. `0` disables. |
| `IDLE_TIMEOUT` | `600` | Seconds of silence before a connection is closed. `0` disables. |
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
| `WATCH_NEEDED` | `3` | Consecutive successful checks before auto-revert. |
| `DRAIN_HOURS` | `24` | Hours without a LAN client before a draining proxy stops. |

Run `ipv6-proxy on` again after a change. The proxy itself reads its settings from the environment, so it also runs without systemd:

```bash
PROXY_PORT=8080 python3 ipv6-connect-proxy.py
```

## Security

- Clients are limited by IP address. A password is optional and travels unencrypted.
- Only destination ports 80 and 443 are allowed unless you change `ALLOWED_PORTS`.
- It listens on the local host only until you run `lan-on`.
- Private, loopback, link-local, CGNAT (`100.64.0.0/10`) and other non-global destinations are refused with `403`, unless listed in `ALLOWED_DESTINATIONS`.
- The default NAT64 gateways are run by third parties. They can see destination addresses and any unencrypted traffic sent through them. Set `NAT64_PREFIXES` to empty, or to your own gateway, to avoid this.

See [SECURITY.md](SECURITY.md) for limits and how to report a problem.

## License

[MIT](LICENSE)
