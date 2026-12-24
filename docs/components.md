# Components

```mermaid
flowchart LR
    CONF["~/.config/ipv6-proxy.conf"]
    subgraph control [Control]
        CLI["Ansible playbook"]
    end
    subgraph data [Traffic]
        PROXY["ipv6-connect-proxy.service<br/>ipv6-connect-proxy.py"]
        SESSION["Shells and new user services"]
        SVC["Services in PROXY_SERVICES"]
    end
    CONF --> CLI
    CONF --> PROXY
    CLI -- "starts and stops" --> PROXY
    CLI -- "sets proxy variables" --> SESSION
    CLI -- "writes drop-ins, restarts" --> SVC
    SESSION --> PROXY
    SVC --> PROXY
    PROXY --> NET((Internet))
    PROXY -- "one JSON line per connection" --> LOG[("access.log, a new file each day")]
    PROM[Prometheus] -- "GET /metrics" --> PROXY
```

The playbook is `playbooks/ipv6-proxy.yml`; it runs the role in `roles/ipv6_proxy/`.

The proxy does not need the playbook or systemd. It reads its settings from environment variables.

## Files created at run time

Paths are for user mode. With `system=true` they are under `/etc`, `/run` and `/var/log/ipv6-proxy`.

| Path | Purpose | Removed by |
| --- | --- | --- |
| `~/.config/environment.d/90-ipv6-proxy.conf` | Proxy variables for new login sessions | `stop`, `global-off` |
| `~/.config/ipv6-proxy.env` | Same variables, for loading into a shell | `stop`, `global-off` |
| `~/.config/systemd/user/NAME.service.d/ipv6-proxy.conf` | Drop-in for each routed service | `stop` |
| `~/.local/state/ipv6-proxy/access.log` and `access.log.DATE` | JSON log, with `LOG_FILE` | `LOG_KEEP_DAYS` |

## References

- [`systemd.service`](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) and [`systemd.exec`](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html): the unit, `EnvironmentFile=` and the sandbox options such as `ProtectSystem=`.
- [`environment.d`](https://www.freedesktop.org/software/systemd/man/latest/environment.d.html) and [`systemd.unit`](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html): the files created at run time.
- [XDG Base Directory Specification](https://specifications.freedesktop.org/basedir-spec/latest/): `~/.config` and `~/.local/state`.
- [Ansible playbooks](https://docs.ansible.com/ansible/latest/playbook_guide/playbooks_intro.html).

Back to the [documentation index](README.md).
