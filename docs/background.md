# Background: what happened and why this exists

## The problem

On 2026-12-23 the IPv4 side of an internet connection went down while IPv6 kept working. Two groups of traffic broke:

- **Programs that did not switch to IPv6**, even though the sites they used support it.
- **Sites that have no IPv6 address**, which became unreachable for every program.

```mermaid
flowchart LR
    A[Program using IPv4] --> H[Host]
    B[Program using IPv6] --> H
    H -- "IPv4 WAN: down" --x D[Dual-stack site]
    H -- "IPv4 WAN: down" --x F[IPv4-only site]
    H -- "IPv6 WAN: works" --> D
```

## The solution

A small HTTP proxy runs on the host. Programs connect to it over local IPv4, and it chooses a working route out. Sites with IPv6 are reached directly. IPv4-only sites are reached through a NAT64 gateway, a server on the internet that accepts IPv6 and forwards to IPv4.

```mermaid
flowchart LR
    A[Programs on the host] --> P[ipv6-proxy]
    L[LAN clients, optional] --> P
    P -- IPv6 --> D[Site with IPv6]
    P -- IPv6 --> G[NAT64 gateway]
    G -- IPv4 --> F[IPv4-only site]
```

The proxy is a temporary measure. When IPv4 returns, `ansible-playbook playbooks/ipv6-proxy.yml -e cmd=stop` removes the setup.

## How the project developed

```mermaid
flowchart LR
    S1["1. Emergency fix<br/>Proxy and script for one service on one host"]
    S2["2. Wider use<br/>Whole user session, LAN clients, plain HTTP, NAT64"]
    S3["3. Generalization<br/>No host-specific or service-specific code"]
    S1 --> S2 --> S3
```

The last step made these changes:

| Area | Before | After |
| --- | --- | --- |
| Routed services | One service, hard-coded | Any systemd user services, listed in `PROXY_SERVICES`. None by default. |
| Settings | Spread over the script, the unit and drop-ins | One file, `~/.config/ipv6-proxy.conf` |
| Paths | One user's home directory | Relative to the current user |
| Listen address | `0.0.0.0` in the supplied unit | `127.0.0.1`. LAN access is opt-in with `lan-on`. |
| Refused destinations | Private and local ranges | All non-global ranges, including `100.64.0.0/10`. Exceptions go in `ALLOWED_DESTINATIONS`. |
| Reachability checks | Fixed URLs | `CHECK_URL` and `CHECK_URL_V4ONLY` |

## Limits

- Only TCP through a proxy (HTTP, HTTPS, SOCKS5) is covered. UDP, QUIC, ping, and programs that ignore proxy settings are not.
- The host needs working IPv6 and a DNS resolver it can reach without IPv4.
- IPv4-only sites depend on a NAT64 gateway. The default gateways are third-party services with no guarantee of speed or availability.

See the [documentation index](README.md) for how each part works.

## References

- [RFC 6146](https://www.rfc-editor.org/rfc/rfc6146.html), Stateful NAT64: the gateway that forwards IPv6 to IPv4.
- [RFC 6147](https://www.rfc-editor.org/rfc/rfc6147.html), DNS64: the usual companion of NAT64. The proxy does not need it, because it builds the addresses itself.
- [Public NAT64 services](https://nat64.net/public-providers) and [level66 NAT64](https://level66.services/services/nat64/): the third-party gateways.
