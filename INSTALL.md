# Installation

Installs the proxy with an Ansible playbook, for the current user. No root access is needed, except for the optional firewall and linger steps.

## 1. Check the requirements

- Linux with systemd user services
- Python 3.8 or later
- `ansible-core` 2.16 or later, `curl`, and `ss` (iproute2)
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
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=install
```

This copies the proxy to `~/.local/bin`, its unit to `~/.config/systemd/user`, and creates `~/.config/ipv6-proxy.conf` if there is none. `make install` does the same. Run every playbook command from the root of this repository.

## 3. Configure

Edit `~/.config/ipv6-proxy.conf`. The defaults work for a single machine.

- **Services:** list systemd user services to route through the proxy in `PROXY_SERVICES`. `start` and `stop` restart them.
- **NAT64:** the default gateways are run by third parties. Set `NAT64_PREFIXES=` to disable them.

See [Configuration](README.md#configuration) for all settings.

### Blocking a client

```bash
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=block -e address=192.168.1.50     # one address, or a network such as 192.168.1.0/24
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=unblock -e address=192.168.1.50
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=clients
```

The change applies at once. See [README](README.md#client-lists).

### LAN access

The proxy listens on the local host only. To let other machines use it, set a [password](README.md#password), then:

```bash
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=lan-on
```

Without `PROXY_AUTH` this refuses. To let every client in `ALLOWED_CLIENTS` in without a password, add `-e no_auth=true`. Limit `ALLOWED_CLIENTS` to your own networks. If a firewall is active, allow the port from your LAN only. For example, with `ufw`, adjusting the subnet:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 18118 proto tcp
```

## 4. Start

```bash
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=start
```

This starts the proxy, sets the proxy variables for new sessions and new user services, and restarts the services in `PROXY_SERVICES`.

To set only the proxy variables, use `ansible-playbook playbooks/ipv6-proxy.yml -e cmd=global-on`. It does not touch services.

Load the variables into a shell that is already open with:

```bash
. ~/.config/ipv6-proxy.env
```

## 5. Verify

```bash
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=status
curl -x http://127.0.0.1:18118 https://www.google.com/ -o /dev/null -w '%{http_code}\n'
journalctl --user -u ipv6-connect-proxy.service -n 20
```

`curl` should print a status other than `000`. The log line for the request shows the route used: `v6`, `v4` or `nat64`.

### Log and metrics

The settings file that `cmd=install` creates has `LOG_FILE=access.log` on. Add `-e monitoring=false` to `cmd=install` or `cmd=start` to turn the log file and `/metrics` off ([README](README.md#monitoring-on-or-off)).

```bash
tail -n 3 ~/.local/state/ipv6-proxy/access.log
curl --noproxy '*' -s http://127.0.0.1:18118/metrics | head
```

For Prometheus, see [README](README.md#prometheus-metrics).

## When IPv4 returns

The proxy stays on until you turn it off. Check `ansible-playbook playbooks/ipv6-proxy.yml -e cmd=status`, and when "check via IPv4" succeeds, run:

```bash
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=stop
```

Shells that were already open keep the variables; see [Uninstall](#uninstall) for the `unset` command.

## Optional: run without a login session

User services normally stop at logout and start at login. To keep the proxy running from boot:

```bash
sudo loginctl enable-linger "$USER"
```

## System-wide instead

```bash
sudo make install-system
sudo ansible-playbook playbooks/ipv6-proxy.yml -e cmd=start -e system=true
```

Remove with `sudo make uninstall-system`.

## systemd units

`cmd=install` copies these files for you. They are shown here so you can read them before installing, or create them by hand.

### User units

Location: `~/.config/systemd/user/`. `%h` is your home directory and `%E` your configuration directory.

#### `systemd/ipv6-connect-proxy.service`

```ini
[Unit]
Description=IPv6-first HTTP proxy (IPv4 WAN outage workaround)

[Service]
# Settings (PROXY_BIND, ALLOWED_CLIENTS, ...): see ipv6-proxy.conf.example
EnvironmentFile=-%E/ipv6-proxy.conf
ExecStart=/usr/bin/env python3 %h/.local/bin/ipv6-connect-proxy.py
# 'systemctl reload' re-reads ALLOWED_CLIENTS and BLOCKED_CLIENTS from this file
Environment=CLIENT_LISTS_FILE=%E/ipv6-proxy.conf
ExecReload=/bin/kill -HUP $MAINPID
Restart=always
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
# the one writable folder, for LOG_FILE. A path elsewhere needs its own ReadWritePaths.
ReadWritePaths=-%h/.local/state/ipv6-proxy
PrivateTmp=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=default.target
```

By hand, after copying `ipv6-connect-proxy.py` to `~/.local/bin` and saving the files above:

```bash
mkdir -p -m700 ~/.local/state/ipv6-proxy
systemctl --user daemon-reload
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=start
```

`start` enables and starts the proxy. To run only the proxy, without the playbook: `systemctl --user enable --now ipv6-connect-proxy.service`.

### System units

Location: `/etc/systemd/system/`. The programs must be in `/usr/local/bin`.

#### `systemd/system/ipv6-connect-proxy.service`

```ini
[Unit]
Description=IPv6-first HTTP proxy (IPv4 WAN outage workaround)
After=network.target

[Service]
# Settings (PROXY_BIND, ALLOWED_CLIENTS, ...): see ipv6-proxy.conf.example
EnvironmentFile=-/etc/ipv6-proxy.conf
ExecStart=/usr/bin/env python3 /usr/local/bin/ipv6-connect-proxy.py
# The temporary account cannot read the settings file, so a reload copies the two
# client lists, and nothing else, to a file it can read.
RuntimeDirectory=ipv6-proxy
Environment=CLIENT_LISTS_FILE=/run/ipv6-proxy/lists
ExecReload=+/bin/sh -c 'grep -E "^[[:space:]]*(ALLOWED|BLOCKED)_CLIENTS=" /etc/ipv6-proxy.conf > /run/ipv6-proxy/lists || true; chmod 644 /run/ipv6-proxy/lists'
ExecReload=/bin/kill -HUP $MAINPID
# own unprivileged account, created and removed by systemd
DynamicUser=yes
Restart=always
RestartSec=3
CapabilityBoundingSet=
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
# /var/log/ipv6-proxy, owned by the temporary account, for LOG_FILE
LogsDirectory=ipv6-proxy
LogsDirectoryMode=0700
PrivateTmp=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=multi-user.target
```

By hand:

```bash
sudo systemctl daemon-reload
sudo ansible-playbook playbooks/ipv6-proxy.yml -e cmd=start -e system=true
```

### Common commands

Add `sudo` and drop `--user` for the system units.

```bash
systemctl --user status ipv6-connect-proxy.service
systemctl --user reload ipv6-connect-proxy.service    # apply the client lists
systemctl --user restart ipv6-connect-proxy.service   # apply other settings
journalctl --user -u ipv6-connect-proxy.service -f
```

## Upgrade

`cmd=install` keeps your settings file, so new settings are not added to it. The first release is 0.1.0; the internal versions before it had higher numbers.

- From internal 0.2.0 or earlier: only ports 80 and 443 are now allowed. Set `ALLOWED_PORTS` if your programs use others.
- From internal 0.5.0 or earlier: add `LOG_FILE=access.log` to get the log file.
- From internal 0.7.0 or earlier: auto-revert is gone, and the `ipv6-proxy` script is replaced by the playbook. `cmd=install` removes the script and the timer. Delete `WATCH_NEEDED` and `DRAIN_HOURS` from your settings file, and turn the proxy off yourself when IPv4 returns. `lan-on` now needs `PROXY_AUTH` or `-e no_auth=true`; a proxy that already listens on the LAN keeps doing so.

The restart drops open connections.

Repeat step 2 from the new version, then:

```bash
systemctl --user try-restart ipv6-connect-proxy.service
```

## Uninstall

```bash
ansible-playbook playbooks/ipv6-proxy.yml -e cmd=uninstall
```

This turns the proxy off and removes the program and unit. Your settings file and log files are kept.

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
| Log says `blocked client` | The client IP is in `BLOCKED_CLIENTS`. Run `ansible-playbook playbooks/ipv6-proxy.yml -e cmd=unblock -e address=ADDRESS`. |
| `status` shows `log:     no file` | `LOG_FILE` is empty. Set it and run `ansible-playbook playbooks/ipv6-proxy.yml -e cmd=start`. |
| `403 Forbidden` | The destination is a private or local address. Add it to `NO_PROXY` on the client, or to `ALLOWED_DESTINATIONS`. |
| `502 Bad Gateway` | No route worked. The log line contains the error. |
| `cmd=stop` refuses to run | IPv4 is still down. Add `-e force=true` to override. |
