# Installation

Installs the proxy and its control script for the current user. No root access is needed, except for the optional firewall and linger steps.

## 1. Check the requirements

- Linux with systemd user services
- Python 3.8 or later
- `bash`, `curl`, and `ss` (iproute2)
- Working IPv6 connectivity

```bash
python3 --version
systemctl --user show-environment >/dev/null && echo "systemd user manager: ok"
curl -6 -sS -m 8 -o /dev/null -w 'IPv6: %{http_code}\n' https://www.google.com/
```

If the last command prints `000`, IPv6 does not work and the proxy cannot help.

## 2. Install the files

Run from the root of this repository:

```bash
make install
```

This copies the two programs to `~/.local/bin`, the units to `~/.config/systemd/user`, and creates `~/.config/ipv6-proxy.conf` if there is none. The commands below assume `~/.local/bin` is in your `PATH`.

## 3. Configure

Edit `~/.config/ipv6-proxy.conf`. The defaults work for a single machine.

- **Services:** list systemd user services to route through the proxy in `PROXY_SERVICES`. `on` and `off` restart them.
- **NAT64:** the default gateways are run by third parties. Set `NAT64_PREFIXES=` to disable them.

See [Configuration](README.md#configuration) for all settings.

### LAN access

The proxy listens on the local host only. To let other machines use it:

```bash
ipv6-proxy lan-on
```

Limit `ALLOWED_CLIENTS` to your own networks, and consider a password: see [Password](README.md#password). If a firewall is active, allow the port from your LAN only. For example, with `ufw`, adjusting the subnet:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 18118 proto tcp
```

## 4. Start

```bash
ipv6-proxy on
```

This starts the proxy and the auto-revert timer, sets the proxy variables for new sessions and new user services, and restarts the services in `PROXY_SERVICES`.

To set only the proxy variables, use `ipv6-proxy global-on`. It does not start the timer, so turn it off yourself when IPv4 returns.

Load the variables into a shell that is already open with:

```bash
. ~/.config/ipv6-proxy.env
```

## 5. Verify

```bash
ipv6-proxy status
curl -x http://127.0.0.1:18118 https://www.google.com/ -o /dev/null -w '%{http_code}\n'
journalctl --user -u ipv6-connect-proxy.service -n 20
```

`curl` should print a status other than `000`. The log line for the request shows the route used: `v6`, `v4` or `nat64`.

## Optional: run without a login session

User services normally stop at logout and start at login. To keep the proxy running from boot:

```bash
sudo loginctl enable-linger "$USER"
```

## System-wide instead

```bash
sudo make install-system
sudo ipv6-proxy --system on
```

Remove with `sudo make uninstall-system`.

## Upgrade

Before upgrading from 0.2.0 or earlier: only ports 80 and 443 are now allowed. Set `ALLOWED_PORTS` if your programs use others.

Repeat step 2 from the new version, then:

```bash
systemctl --user try-restart ipv6-connect-proxy.service
```

## Uninstall

```bash
make uninstall
```

This turns the proxy off and removes the programs and units. Your settings file and log files are kept.

Open shells keep the proxy variables until you close them or run:

```bash
unset HTTPS_PROXY https_proxy HTTP_PROXY http_proxy NO_PROXY no_proxy NODE_USE_ENV_PROXY
```

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `could not restart NAME` | A service in `PROXY_SERVICES` does not exist or fails to start. Check its journal. |
| `407` | The client sent no password or a wrong one. See `PROXY_AUTH`. |
| `403` on an unusual port | The port is not in `ALLOWED_PORTS`. |
| `503` | A connection limit was reached. |
| Log says `rejected client` | The client IP is not in `ALLOWED_CLIENTS`. |
| `403 Forbidden` | The destination is a private or local address. Add it to `NO_PROXY` on the client, or to `ALLOWED_DESTINATIONS`. |
| `502 Bad Gateway` | No route worked. The log line contains the error. |
| `off` refuses to run | IPv4 is still down. Use `off --force` to override. |
