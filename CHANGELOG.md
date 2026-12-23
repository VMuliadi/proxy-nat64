# Changelog

## 0.2.0

- Malformed `CONNECT` targets get `400`.
- All settings are validated. New `ipv6-proxy check-config`. The settings file is parsed, not executed.
- Graceful shutdown with `SHUTDOWN_GRACE`.
- `--help` and `--version` in both programs.

## 0.1.0

- Generic IPv6-first HTTP proxy with NAT64 fallback, and a control script for systemd user services.
- Automated tests, `Makefile`, lint and CI.
