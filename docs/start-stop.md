# Turning on and off

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Off
    Off --> On: start
    On --> Off: stop
```

| State | Proxy | Proxy variables and service drop-ins |
| --- | --- | --- |
| Off | stopped | removed |
| On | running | set |

## What `start` does

The order matters. The playbook writes a drop-in for each service in `PROXY_SERVICES` and starts the proxy first. Only then does it set the proxy variables for the session and restart the services, so nothing is pointed at a proxy that is not running yet. A service that fails to restart is reported; the others still restart.

`stop` undoes these steps: it removes the variables and drop-ins, restarts the services without the proxy, and stops the proxy.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant X as Ansible playbook
    participant M as systemd user manager
    participant P as Proxy service
    participant V as Services in PROXY_SERVICES
    U->>X: cmd=start
    X->>X: Read ipv6-proxy.conf
    X->>X: Write a drop-in for each service
    X->>M: Reload units
    X->>M: Enable and restart proxy
    M->>P: Start
    X->>M: Set proxy variables for the session
    X->>M: Restart listed services
    M->>V: Restart with proxy variables
    V->>P: Outbound traffic now uses the proxy
    X-->>U: Result of each restart
```

`global-on` is a smaller mode: it runs the proxy and sets the session variables, without service drop-ins.

## References

- [`systemd.unit`](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html): drop-in files in `NAME.service.d/`.
- [`ansible.builtin.systemd_service`](https://docs.ansible.com/ansible/latest/collections/ansible/builtin/systemd_service_module.html): reloading units, and starting, stopping and restarting services.
- [`systemctl`](https://www.freedesktop.org/software/systemd/man/latest/systemctl.html): `import-environment` and `unset-environment`.
- [`environment.d`](https://www.freedesktop.org/software/systemd/man/latest/environment.d.html): variables for new login sessions.
- [curl: proxy environment variables](https://everything.curl.dev/usingcurl/proxies/env.html): `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY`. Each program decides whether it follows them.
- [Ansible playbooks](https://docs.ansible.com/ansible/latest/playbook_guide/playbooks_intro.html).

Back to the [documentation index](README.md).
