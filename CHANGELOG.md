# Changelog

## Unreleased

None.

## 0.2.0 (2026-12-24)

- **Changed:** the playbook is now `playbooks/ipv6-proxy.yml`, with the same commands and variables. Its logic is in the role `roles/ipv6_proxy/`.
- **Deprecated:** `ansible/ipv6-proxy.yml` still works and prints a warning. It will be removed in the next release.
- Systemd units are reloaded, started, stopped and restarted with `ansible.builtin.systemd_service`. Handlers restart the proxy on `start` and reload it after client list changes; `lan-on` and `lan-off` use `systemctl try-restart`.
- Fix: units stuck in `reloading` are restarted for real. `systemd_service` only starts a reloading unit, which does nothing; the playbook now follows up with a real `systemctl restart`.
- Restart failures no longer abort the remaining units: each failure is reported with the unit name and the `journalctl` command to check, while unit environment values stay hidden (`no_log`).
- Fix: `ipv6-proxy.env` is quoted correctly when a value contains `'`.

## 0.1.0 (2026-12-23)

First public release. Version numbers start again here: the internal versions below are older, although their numbers are higher. The changes listed are those since internal version 0.7.0.

- **Breaking:** `lan-on` refuses when `PROXY_AUTH` is empty. Set a password, or add `-e no_auth=true` for the old behaviour.
- Security: a new settings file is created with mode `0600`; files that may hold a password are never readable by others, not even briefly; `NO_PROXY_LIST` is checked; Python imports nothing from the checkout; `proxy_root` needs `system=true` and an absolute path.
- Fix: `cmd=uninstall -e force=false` no longer stops while IPv4 is down.
- `start`, `stop` and `status` run fewer steps. The direct network checks give up connecting after 5 seconds.
- The playbook needs `ansible-core` 2.16 or later.
- Development: pinned tools in `requirements-dev.txt`; `make test-proxy` and `make test-playbook`.
- Playbook variable `monitoring=true|false` (setting `MONITORING`) turns the log file and `/metrics` on or off.
- **Removed:** auto-revert when IPv4 returns: the `watch` command, its timer and units, draining, `revert.log`, `WATCH_NEEDED` and `DRAIN_HOURS`. Turn the proxy off with `cmd=stop`.
- **Changed:** the `ipv6-proxy` Bash script is replaced by `ansible/ipv6-proxy.yml`, which also installs and uninstalls (`cmd=install`, `uninstall`, `start`, `stop`). The interactive menu is gone. Needs `ansible-core`. New proxy options `--config` and `--dump-settings`.

## Internal versions, never released

### 0.7.0

- Client blacklist `BLOCKED_CLIENTS`, checked before the whitelist.
- Client lists are re-read on `systemctl reload`, without a restart.
- `ipv6-proxy block`, `unblock`, `allow`, `disallow`, `clients`.
- The install guide shows the systemd units.

### 0.6.1

- Fix, broken since 0.2.0: `CONNECT` to an IPv6 address written without brackets got `400`.
- A refused `CONNECT` target is shown in the log line again.

### 0.6.0

- JSON log file (`LOG_FILE`), a new file each day, `LOG_KEEP_DAYS`.
- Prometheus metrics at `GET /metrics`.
- `/metrics` and `/health` also accept the `Authorization` header.

### 0.5.0

- System-wide mode: `ipv6-proxy --system`, `make install-system`, system units.
- Running without systemd, with a `launchd` sample for macOS.

### 0.4.0

- SOCKS5 on the same port.
- `GET /health` with route state and counters, shown by `ansible-playbook ansible/ipv6-proxy.yml -e cmd=status`.
- NAT64 discovery with `auto` in `NAT64_PREFIXES`.
- Optional IPv6 listener: `PROXY_BIND6`.
- Private IPv4 addresses wrapped in a NAT64 address are refused.

### 0.3.0

- **Changed default:** only destination ports 80 and 443 are allowed. See `ALLOWED_PORTS`.
- Connection limits (`MAX_CONNECTIONS`, `MAX_PER_CLIENT`) and `IDLE_TIMEOUT`.
- Optional authentication: `PROXY_AUTH`, `PROXY_AUTH_EXEMPT`.
- `SECURITY.md`.

### 0.2.0

- Malformed `CONNECT` targets get `400`.
- All settings are validated. New `ipv6-proxy check-config`. The settings file is parsed, not executed.
- Graceful shutdown with `SHUTDOWN_GRACE`.
- `--help` and `--version` in both programs.

### 0.1.0

- Generic IPv6-first HTTP proxy with NAT64 fallback, and a control script for systemd user services.
- Automated tests, `Makefile`, lint and CI.
