# Security

## Reporting a problem

Report vulnerabilities privately with **Security → Report a vulnerability** on the repository's GitHub page. Do not open a public issue. Include the version (`python3 ipv6-connect-proxy.py --version`), the settings with passwords removed, and steps to reproduce.

## What protects the proxy

1. It listens on `127.0.0.1` unless you run `lan-on`, which refuses without `PROXY_AUTH` unless you add `-e no_auth=true`.
2. Only addresses in `ALLOWED_CLIENTS` may connect. Those in `BLOCKED_CLIENTS` are dropped first. A device that changes its address gets past a block.
3. Optional password authentication (`PROXY_AUTH`).
4. Non-global destinations are refused unless listed in `ALLOWED_DESTINATIONS`.
5. Only ports in `ALLOWED_PORTS` can be reached. The default is 80 and 443.
6. Connection limits and an idle timeout.

## What is recorded

The journal and, with `LOG_FILE`, the log file hold which sites each client address visited, and when. The file is readable by its owner only; old days are removed after `LOG_KEEP_DAYS`. `/metrics` lists client addresses and traffic volumes, but no sites. Any client in `ALLOWED_CLIENTS` can read it, unless `PROXY_AUTH` requires it to log in. Passwords are never written to either.

## What it does not protect against

- **Listeners on the LAN.** Basic credentials are sent unencrypted between client and proxy. Anyone who can capture that traffic can read them. Do not reuse an important password.
- **Other users on the same host.** With the default `PROXY_AUTH_EXEMPT`, any local account can use the proxy without a password.
- **Password guessing.** Failed logins are logged but not slowed down or blocked. Use long random passwords.
- **The NAT64 gateway.** The default gateways are run by third parties. They see destination addresses and any unencrypted traffic.
- **A shared checkout.** With `system=true`, root runs the playbook and the proxy program from this folder. Only root, or the person running the playbook, may be able to write to it.
- **Plain HTTP.** The proxy and every network on the way can read it.
- **The internet.** This proxy is not built to be exposed to it. Do not add public networks to `ALLOWED_CLIENTS`.
