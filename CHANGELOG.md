# Changelog

## 0.7.0

- Client blacklist `BLOCKED_CLIENTS`, checked before the whitelist.
- Client lists are re-read on `systemctl reload`, without a restart.
- `ipv6-proxy block`, `unblock`, `allow`, `disallow`, `clients`.
- The install guide shows the systemd units.

## 0.6.1

- Fix, broken since 0.2.0: `CONNECT` to an IPv6 address written without brackets got `400`.
- A refused `CONNECT` target is shown in the log line again.

## 0.6.0

- JSON log file (`LOG_FILE`), a new file each day, `LOG_KEEP_DAYS`.
- Prometheus metrics at `GET /metrics`.
- `/metrics` and `/health` also accept the `Authorization` header.

## 0.5.0

- System-wide mode: `ipv6-proxy --system`, `make install-system`, system units.
- Running without systemd, with a `launchd` sample for macOS.

## 0.4.0

- SOCKS5 on the same port.
- `GET /health` with route state and counters, shown by `ipv6-proxy status`.
- NAT64 discovery with `auto` in `NAT64_PREFIXES`.
- Optional IPv6 listener: `PROXY_BIND6`.
- Private IPv4 addresses wrapped in a NAT64 address are refused.

## 0.3.0

- **Changed default:** only destination ports 80 and 443 are allowed. See `ALLOWED_PORTS`.
- Connection limits (`MAX_CONNECTIONS`, `MAX_PER_CLIENT`) and `IDLE_TIMEOUT`.
- Optional authentication: `PROXY_AUTH`, `PROXY_AUTH_EXEMPT`.
- `SECURITY.md`.

## 0.2.0

- Malformed `CONNECT` targets get `400`.
- All settings are validated. New `ipv6-proxy check-config`. The settings file is parsed, not executed.
- Graceful shutdown with `SHUTDOWN_GRACE`.
- `--help` and `--version` in both programs.

## 0.1.0

- Generic IPv6-first HTTP proxy with NAT64 fallback, and a control script for systemd user services.
- Automated tests, `Makefile`, lint and CI.
