# Choosing a route

The proxy resolves the host name, removes refused addresses, and tries the rest with IPv6 first.

```mermaid
flowchart LR
    R[Request for a host] --> PORT{"Port in ALLOWED_PORTS?"}
    PORT -- no --> E403
    PORT -- yes --> DNS[Resolve host name]
    DNS --> BL{"Address allowed?"}
    BL -- "no address allowed" --> E403[403 Forbidden]
    BL -- yes --> V6{"Direct IPv6 connects?<br/>10 s limit"}
    V6 -- yes --> OK6[Route: v6]
    V6 -- "no, or no IPv6 address" --> DOWN{"IPv4 marked down?"}
    DOWN -- yes --> N64
    DOWN -- no --> V4{"Direct IPv4 connects?<br/>3 s limit"}
    V4 -- yes --> OK4[Route: v4]
    V4 -- "timeout or unreachable" --> MARK[Mark IPv4 down for 60 s] --> N64
    V4 -- "other error, such as refused" --> E502[502 Bad Gateway]
    N64{"A NAT64 gateway connects?<br/>5 s limit each"}
    N64 -- yes --> OKN[Route: nat64]
    N64 -- no --> E502
```

- Marking IPv4 as down avoids a 3 second wait on every request during an outage.
- A NAT64 gateway that times out or is unreachable is also skipped for 60 seconds.
- At most two IPv4 addresses per host are tried through NAT64.
- The times are defaults. See [Configuration](../README.md#configuration).

## NAT64 addresses

A NAT64 gateway owns a `/96` IPv6 prefix. The proxy puts the site's IPv4 address in the last 32 bits:

```text
gateway prefix   2001:67c:2960:6464::/96
IPv4 address     140.82.112.3            (hex 8c.52.70.03)
connect to       2001:67c:2960:6464::8c52:7003
```

[Request handling](requests.md) shows these routes step by step.

## References

- [RFC 6146](https://www.rfc-editor.org/rfc/rfc6146.html), Stateful NAT64: what a NAT64 gateway does.
- [RFC 6052, section 2.2](https://www.rfc-editor.org/rfc/rfc6052.html#section-2.2), IPv4-Embedded IPv6 Address Format: how the IPv4 address goes into the last 32 bits of a `/96` prefix.
- [RFC 8305](https://www.rfc-editor.org/rfc/rfc8305.html), Happy Eyeballs Version 2: the standard way to prefer IPv6. This proxy is simpler: it tries the routes one after another, not at the same time.
- [Public NAT64 services](https://nat64.net/public-providers) and [level66 NAT64](https://level66.services/services/nat64/): the operators of the default gateways.

Back to the [documentation index](README.md).
