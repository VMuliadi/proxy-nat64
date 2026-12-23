# Work plan

Covers every gap found in the project review. Authentication is included as an optional setting, off by default.

## Status on 2026-12-23

| Phase | State |
| --- | --- |
| 1 Foundation | Done. CI has not run: the repository has no remote yet. |
| 2 Robustness | Done |
| 3 Security | Done |
| 4 Features | Done. NAT64 discovery is tested with stand-ins only: this network has no DNS64. |
| 5 Other platforms | Built. System-wide mode is tested with stand-ins only. The macOS sample is untested. |
| 6.1 Diagrams, 6.2 graph, 6.5 upgrade | Done |
| 6.3 License name | Unchanged, no change requested |
| 6.4 Serena config | Not done, needs the owner's approval |
| 7 Client whitelist and blacklist | Done, 0.7.0. Not yet installed on this machine. System mode reload is tested with stand-ins only. |
| 8 Log file and metrics | Done, 0.6.0, live on this machine. Prometheus 2.53.3 scraped it on 2026-12-23 and its queries returned data. 0.6.1 fixes a parsing fault found by the new log. |

Phases are in working order: each one depends on the phases before it. Sizes are rough: S is under an hour, M is a few hours, L is a day or more.

## Decisions needed from the owner

Work can start without these. Each has a default that is used until the owner says otherwise.

| Decision | Default |
| --- | --- |
| Create a git repository in this folder | Yes, on a `main` branch, nothing pushed |
| Where the project is hosted, which decides the CI format | GitHub Actions |
| Name in `LICENSE` | Keep `vmuliadi` |
| Default for allowed ports (task 3.1) | `80,443`. This blocks other ports until configured. |
| Fix the global Serena config | Leave untouched |
| Upgrade the copy installed on this machine | Not until phase 3 is finished |

## Phase 1: Foundation

Makes every later change checkable.

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 1.1 | Create the git repository and commit the current state | S | `git log` shows the first commit |
| 1.2 | Add a `VERSION` file starting at `0.1.0` and a `CHANGELOG.md` | S | Both files exist and agree |
| 1.3 | Put the proxy start-up behind `if __name__ == "__main__"` so tests can import it | S | Importing the file starts nothing |
| 1.4 | Proxy tests in `tests/`, standard-library `unittest` only. They start the proxy on a spare port with fake local sites, allowed through `ALLOWED_DESTINATIONS=127.0.0.0/8`. Cover tunnels, plain HTTP, refused clients, refused destinations, header rewriting and NAT64 address building. | M | `python3 -m unittest` passes without internet access |
| 1.5 | Script tests in `tests/`: the throwaway-home checks used during the rework, with `systemctl` and `journalctl` replaced by stubs. Cover `on`, `off`, service routing, LAN switching, auto-revert and draining. | M | One command runs them and reports pass or fail |
| 1.6 | `Makefile` with `install`, `uninstall`, `test` and `lint`. `INSTALL.md` then uses `make install`. | S | `make install` into an empty home gives the same files as the manual steps |
| 1.7 | Lint with `shellcheck` and `ruff`, and fix what they report | S | `make lint` is clean |
| 1.8 | CI that runs `make lint test` on every push | S | A push shows a passing run |

## Phase 2: Robustness

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 2.1 | Answer `400` to a malformed `CONNECT` target, such as a missing or non-numeric port | S | The two cases found in the review return `400` and log no Python error |
| 2.2 | Validate settings at start in both programs: numbers, networks, ports, service names. Add `ipv6-proxy check-config`. | M | Each bad value gives one clear message naming the setting |
| 2.3 | Graceful shutdown: on stop, refuse new connections and give open ones `SHUTDOWN_GRACE` seconds (default 10) | S | A transfer in progress finishes when the service is stopped |
| 2.4 | `--help` and `--version` in both programs | S | Both print and exit with status 0 |

## Phase 3: Security

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 3.1 | `ALLOWED_PORTS`: destination ports that may be reached. Accepts a list, ranges, or `*` for all. | S | A request to port 25 returns `403` with the default |
| 3.2 | Limits: `MAX_CONNECTIONS` (default 512), `MAX_PER_CLIENT` (default 128), `IDLE_TIMEOUT` (default 600 s, 0 disables) | M | A silent tunnel is closed after the timeout, and a client over its limit is refused |
| 3.3 | Optional authentication, described below | M | See the checks below |
| 3.4 | `SECURITY.md` with how to report a problem and what the proxy does not protect against | S | File exists and is linked from the README |

### 3.3 Optional authentication

Two settings control it:

| Setting | Default | Meaning |
| --- | --- | --- |
| `PROXY_AUTH` | empty | Empty turns authentication off, which is the present behaviour. Otherwise one or more `user:password` pairs separated by commas. |
| `PROXY_AUTH_EXEMPT` | `127.0.0.0/8` | Client networks that never need a password |

- A client outside `PROXY_AUTH_EXEMPT` must send `Proxy-Authorization: Basic`. Without valid credentials it gets `407 Proxy Authentication Required`.
- Programs on the host itself stay exempt by default, so no password is written into session variables or service drop-ins. Setting `PROXY_AUTH_EXEMPT` to empty requires a password from every client; the script then puts the credentials in the proxy URL it hands out.
- The client IP allowlist still applies first. Authentication is an extra check, not a replacement.
- Passwords are compared in constant time and never logged. The log gains the user name.
- When `PROXY_AUTH` is set, the script refuses to start if the settings file is readable by other users.
- Limit to document: Basic credentials travel unencrypted between client and proxy, so anyone who can watch the LAN can read them.

Done when: with `PROXY_AUTH` empty, the existing tests pass unchanged. With it set, a LAN client gets `407` without credentials, `407` with wrong ones and a working connection with correct ones, and a local client works without any.

## Phase 4: Features

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 4.1 | NAT64 discovery: the word `auto` in `NAT64_PREFIXES` looks up `ipv4only.arpa` (RFC 7050) and uses the network's own gateway, ahead of the listed ones. Only `/96` prefixes. | M | On a network with DNS64 the discovered prefix is used. Without one the list is used as before. |
| 4.2 | Health and counters: `GET /health` sent straight to the proxy port returns status, route states and connection counts as JSON. Allowed clients only. | S | `curl http://127.0.0.1:18118/health` returns JSON, and `ipv6-proxy status` shows it |
| 4.3 | SOCKS5 on the same port, recognised by its first byte. Same client, destination, port and authentication rules. | L | `curl --socks5-hostname` works through all three routes |
| 4.4 | IPv6 clients: new `PROXY_BIND6` setting, off by default, and IPv6 networks accepted in `ALLOWED_CLIENTS`. Starting is refused if IPv6 listening is on while no IPv6 client network is listed. | M | An IPv6 LAN client connects, and a client from a public IPv6 address is refused |

## Phase 5: Other platforms

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 5.1 | System-wide mode: `ipv6-proxy --system` run as root, with units in `/etc/systemd/system`, settings in `/etc/ipv6-proxy.conf` and the proxy under its own unprivileged account | L | `on` and `off` work for system services on a test machine |
| 5.2 | Hosts without systemd: document running the proxy alone, with a sample `launchd` file for macOS | M | A macOS user can start the proxy from the documentation |

Task 5.1 cannot be tested in this session, because `sudo` is blocked here. Task 5.2 needs a Mac. The control script itself stays systemd-only: porting `on`, `off` and auto-revert to another service manager is a separate project.

## Phase 6: Loose ends

These do not depend on the other phases.

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 6.1 | Look at all 14 diagrams once in a Mermaid viewer and fix any that read badly | S | Each diagram has been seen rendered |
| 6.2 | Rebuild the code graph with `graphify update .` | S | `graph.json` is newer than the code |
| 6.3 | Set the `LICENSE` name, if the owner wants a change | S | Owner confirms |
| 6.4 | Repair the global Serena config, if the owner approves | S | `serena project index` runs in this folder |
| 6.5 | Upgrade the copy installed on this machine, with the settings that keep its present behaviour | S | `ipv6-proxy status` runs from `~/.local/bin` and its services still connect |

## Phase 7: Client whitelist and blacklist

Done on 2026-12-23.

The whitelist exists already: `ALLOWED_CLIENTS` lists the only networks that may connect. This phase adds the blacklist and makes both easy to manage.

Rules:

- New setting `BLOCKED_CLIENTS`: addresses and networks, IPv4 or IPv6, separated by commas. Empty by default.
- The blacklist is checked first and always wins, over `ALLOWED_CLIENTS` and over `PROXY_AUTH_EXEMPT`.
- A blacklisted client is dropped: the connection is closed at once, with no HTTP or SOCKS reply, before anything it sent is read.
- Order of checks: blacklist, whitelist, connection limits, password, port, destination.

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 7.1 | `BLOCKED_CLIENTS` in the proxy, validated like `ALLOWED_CLIENTS`. A blocked client is dropped without a reply. | S | A client that is in both lists is dropped. An address in neither list is still rejected as before. |
| 7.2 | Log and count drops: a `blocked client` line, at most one per address per minute, and a `blocked` count in `/health` | S | Repeated attempts from one blocked address give one log line per minute, and the count rises on each attempt |
| 7.3 | Apply list changes without a restart: the proxy re-reads both lists on reload (`SIGHUP`, `systemctl reload`). Open connections from a newly blocked address are closed. Other connections continue. | M | After a reload, a blocked client's open tunnel ends and another client's tunnel keeps working |
| 7.4 | Commands: `ipv6-proxy block ADDRESS`, `unblock ADDRESS`, `allow ADDRESS`, `disallow ADDRESS` and `clients` (shows both lists). Each edits the settings file, validates it and reloads the proxy. | M | `ipv6-proxy block 192.168.1.50` cuts that device off within seconds, and the settings file shows it |
| 7.5 | Safety checks in those commands: refuse to block `127.0.0.1` or a network containing it, and refuse to remove the last whitelist entry | S | Both attempts fail with a clear message and change nothing |
| 7.6 | Tests, `ipv6-proxy.conf.example`, README, `SECURITY.md` and the access control diagram | S | `make lint test` passes and the diagram starts with the blacklist check |

Limits to document:

- Lists match IP addresses only. A device that changes its address gets past a block; block its whole range or use `PROXY_AUTH`.
- Blocking covers clients of the proxy. Blocking destination sites is a different feature and is not in this phase.

## Phase 8: Log file and metrics

Done on 2026-12-23. Design, approved on 2026-12-23: [log file and metrics](superpowers/specs/2026-12-23-log-file-and-metrics-design.md). The design has the field list, the result table and the metric names.

Tasks are in working order. Phase 7 is independent: either phase can go first.

| # | Task | Size | Done when |
| --- | --- | --- | --- |
| 8.1 | One record per finished connection inside the proxy, holding every field of the design: protocol, host, port, route, result, status, bytes, connect time, duration, error type. The plain stdout line is built from it and stays byte-for-byte the same. | M | The existing tests pass unchanged |
| 8.2 | JSON lines file: `LOG_FILE`, written owner-only, one object per record, including rejected and over-limit clients. Scrapes are not logged. | M | Each kind of request in the result table gives one line with the right `result` and `status` |
| 8.3 | Daily rotation at local midnight to `access.log.YYYY-MM-DD`, and `LOG_KEEP_DAYS` (default 14, `0` keeps all) | M | With a faked clock, a line after midnight lands in a new file and files older than the limit are removed |
| 8.4 | Write faults never touch traffic: one warning on stdout, proxy keeps serving, file retried at the next rotation | S | A tunnel works while the log folder is read-only, and the warning appears once |
| 8.5 | Counters, gauges and histograms as named in the design, with the `METRICS_MAX_CLIENTS` cap (default 256, then `client="other"`) | M | Counts match the log lines of a test run, and client number 257 is counted under `other` |
| 8.6 | `GET /metrics` in Prometheus text format, for clients in `ALLOWED_CLIENTS`. `/metrics` and `/health` accept `Authorization` as well as `Proxy-Authorization`. Scrapes are not counted. | M | The output parses with the Prometheus text parser, and a scraper outside the exempt list gets data only with valid credentials |
| 8.7 | Units: make only the log folder writable, in user mode and in system mode | S | The service starts on this machine and writes the file with a read-only home directory |
| 8.8 | Control script: new settings known and validated, `LOG_FILE` on in `ipv6-proxy.conf.example`, `status` shows the log path | S | `ipv6-proxy check-config` accepts the example file and rejects a bad `LOG_KEEP_DAYS` |
| 8.9 | Documents: README section with a sample Prometheus scrape job, settings table, `SECURITY.md` (the file records sites visited per device), architecture diagram, `CHANGELOG.md`, version 0.6.0 | S | `make lint test` passes |
| 8.10 | Live check on this machine: enable the file, scrape `/metrics` once with `curl`, compare with real traffic | S | Numbers in `/metrics` agree with the lines in `access.log` |

Not verified by this phase: a real Prometheus server scraping the endpoint, unless one is available.

## After each phase

- Update `README.md`, `INSTALL.md`, `ipv6-proxy.conf.example` and the diagrams for every new setting.
- Add a `CHANGELOG.md` entry and raise `VERSION`.
- `make lint test` must pass before the phase is called finished.
