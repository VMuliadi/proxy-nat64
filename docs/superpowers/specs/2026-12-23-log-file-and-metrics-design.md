# Log file and metrics: design

Date: 2026-12-23. Status: approved by the owner.

## Intent

The owner wants to see how the proxy is used, per client: total connections, result codes, successes and failures, and the other figures a proxy operator normally watches. Prometheus will scrape the numbers. A JSON log file will hold one record per connection.

## Goals

- `GET /metrics` on the proxy port, in Prometheus text format.
- A JSON lines log file, one object per connection, rotated once a day.
- No new dependency: standard library only.
- Works without systemd.

## Non-goals

- Storing metric history. Prometheus does that.
- Dashboards and alert rules.
- Sites visited per client in the metrics. That detail is in the log file only.
- Changing the plain line on stdout. The journal and the draining check depend on it.

## Anti-goals

- A logging or metrics fault must never stop or slow traffic.
- The metrics output must not grow without limit.
- Passwords must never appear in the log file or the metrics.

## Approaches

| | Approach | Trade-off |
| --- | --- | --- |
| A | The proxy writes the file and serves `/metrics` itself | One process, no dependency. The proxy file grows. |
| B | The proxy prints JSON to stdout, systemd writes the file | Less code, but it breaks the draining check, needs `logrotate`, and gives no file without systemd. |
| C | A separate exporter reads the log and serves `/metrics` | A second service, and live values such as open connections are not in the log. |

The owner picked **A**.

## Decided by the owner

- Prometheus scrapes the metrics.
- The log file is JSON lines.
- Approach A.
- Rotation is per day, not by size.

## Log file

Proposed by Claude unless listed above.

- **Setting `LOG_FILE`:** path of the file. Empty means no file, which is the default in the proxy. The example settings turn it on.
- **Location:** `~/.local/state/ipv6-proxy/access.log`, or `/var/log/ipv6-proxy/access.log` in system mode.
- **Rotation:** at local midnight. Old files are named `access.log.YYYY-MM-DD`.
- **Setting `LOG_KEEP_DAYS`:** old files kept, default 14. `0` keeps all.
- **Permissions:** file and folder readable by the owner only. The file records which sites each device visits.
- **Content:** one object for every connection that today produces a `tx=` line, and one for each rejected or over-limit client. Scrapes of `/metrics` and `/health` are not logged.
- **Faults:** if the file cannot be written, the proxy prints one warning to stdout and keeps serving. It tries the file again at the next rotation.

Fields:

| Field | Example | Meaning |
| --- | --- | --- |
| `time` | `2026-12-23T10:15:02+07:00` | When the connection ended, local time with offset |
| `client` | `192.168.68.50` | Client address |
| `user` | `alice` | Login name. Left out when no password was used. |
| `protocol` | `connect` | `connect`, `http` or `socks5` |
| `method` | `GET` | Plain HTTP only |
| `host`, `port` | `github.com`, `443` | Destination as the client named it |
| `route` | `nat64` | `v6`, `v4`, `nat64`, or `none` if nothing connected |
| `result` | `ok` | See the result table |
| `status` | `200` | See the result table |
| `sent`, `received` | `1907`, `543914` | Bytes from and to the client |
| `connect_ms` | `412` | Time to reach the destination. Left out if nothing connected. |
| `duration_ms` | `3120` | Whole connection |
| `error` | `ConnectionRefusedError` | Failures only: the error type |

Results:

| `result` | `status` | Meaning |
| --- | --- | --- |
| `ok` | 200 | Connected and finished normally |
| `idle` | 200 | Connected, then closed by `IDLE_TIMEOUT` |
| `stopped` | 200 | Connected, then cut by proxy shutdown |
| `bad_request` | 400 | Request not understood |
| `port_refused` | 403 | Port not in `ALLOWED_PORTS` |
| `destination_refused` | 403 | Private or local destination |
| `auth_failed` | 407 | Missing or wrong password |
| `upstream_failed` | 502 | No route reached the destination |
| `over_limit` | 503 | Connection limit reached |
| `client_rejected` | 0 | Client not in `ALLOWED_CLIENTS`; dropped without a reply |

`status` is the HTTP code, or the code HTTP would have used for a SOCKS5 connection.

## Metrics

All names start with `ipv6_proxy_`.

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `connections_total` | counter | `client`, `route`, `result`, `status` | Finished connections |
| `bytes_total` | counter | `client`, `direction` (`sent`, `received`) | Traffic volume |
| `connect_seconds` | histogram | `route` | Time to reach the destination |
| `connection_duration_seconds` | histogram | none | Length of finished connections |
| `open_connections` | gauge | none | Open now |
| `rejected_clients_total` | counter | none | Connections from addresses outside `ALLOWED_CLIENTS` |
| `ipv4_down` | gauge | none | 1 while IPv4 is marked down |
| `nat64_gateway_up` | gauge | `prefix` | 0 while a gateway is being skipped |
| `start_time_seconds` | gauge | none | When the proxy started |
| `info` | gauge | `version` | Always 1 |

- **Success and failure:** read from `result`. `ok` is success. Total connections is the sum over all labels.
- **Client limit:** at most 256 distinct `client` values (`METRICS_MAX_CLIENTS`). Later clients are counted under `client="other"`. Rejected clients never get a label, because their addresses are not bounded.
- **Peak connections:** not exported. Prometheus computes it from `open_connections`.
- **Buckets:** connect time 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10 s. Duration 1, 10, 60, 300, 1800, 3600 s.
- **Counters reset** when the proxy restarts. Prometheus handles that.

## Access to `/metrics`

- Same rule as `/health`: only clients in `ALLOWED_CLIENTS`.
- When `PROXY_AUTH` is set and the scraper is not exempt, it must log in. Prometheus sends an `Authorization` header, not `Proxy-Authorization`, so `/metrics` and `/health` accept either.
- The README gets a sample Prometheus scrape job.

## Constraints

- Python 3.8, standard library only.
- The user unit runs with a read-only home directory. The units must make the log folder writable and nothing else.
- In system mode the proxy runs under a temporary account, so systemd must create and own the log folder.

## Left to the builder

- How the units grant write access to the log folder.
- Whether the file is written through the `logging` module or directly.
- Internal layout of the counters.
- Tests: fields of a log line, daily rotation with a faked clock, old-file cleanup, write failure does not break a tunnel, metrics text parses, client cap, login for `/metrics`.

## Later

Phase 7 of the work plan adds a client blacklist. When it lands, it adds `blocked_clients_total` and a `client_blocked` result here.
