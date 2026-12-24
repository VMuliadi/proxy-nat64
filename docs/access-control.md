# Access control

```mermaid
flowchart LR
    C[Client] --> K{"IP in BLOCKED_CLIENTS?"}
    K -- yes --> DROP[Dropped, nothing sent]
    K -- no --> A{"IP in ALLOWED_CLIENTS?"}
    A -- no --> X[Connection closed]
    A -- yes --> L{"Under the<br/>connection limits?"}
    L -- no --> R503[503]
    L -- yes --> P{"Password needed<br/>and valid?"}
    P -- "needed, not valid" --> R407[407]
    P -- "valid or not needed" --> Q{"Port allowed?"}
    Q -- no --> F
    Q -- yes --> B{"Destination global, or in<br/>ALLOWED_DESTINATIONS?"}
    B -- no --> F[403 Forbidden]
    B -- yes --> O[Connect]
```

The password step applies only when `PROXY_AUTH` is set. A private IPv4 address wrapped in a NAT64 address is judged by the IPv4 address. See [SECURITY.md](../SECURITY.md).

## Refused requests

Two refusals look different to the client. A client whose address is not allowed gets no answer at all: the proxy closes the connection, so it gives nothing away to a scanner. An allowed client that asks for a refused destination, such as a private address, gets `403`.

```mermaid
sequenceDiagram
    autonumber
    participant U as Unknown client
    participant C as Allowed client
    participant P as Proxy
    U->>P: Connect
    P--xU: Close connection, no response
    C->>P: CONNECT 192.168.0.1:443
    P->>P: Destination is private and not in ALLOWED_DESTINATIONS
    P-->>C: 403 Forbidden
```

## LAN client with a password

With `PROXY_AUTH` set, a client that is not in `PROXY_AUTH_EXEMPT` must log in. The first request without credentials gets `407`. The client repeats it with a `Proxy-Authorization` header, and the proxy compares that with `PROXY_AUTH`. Basic credentials travel unencrypted between the client and the proxy.

```mermaid
sequenceDiagram
    autonumber
    participant C as LAN client
    participant P as Proxy
    participant S as Site
    C->>P: CONNECT site:443
    P-->>C: 407, Basic authentication required
    C->>P: CONNECT site:443 with Proxy-Authorization
    P->>P: Compare with PROXY_AUTH
    P->>S: Connect by v6, v4 or nat64
    P-->>C: 200 Connection Established
```

## References

- [RFC 9110, section 15.5.8](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.8), 407 Proxy Authentication Required, with sections [11.7.1](https://www.rfc-editor.org/rfc/rfc9110.html#section-11.7.1), Proxy-Authenticate, and [11.7.2](https://www.rfc-editor.org/rfc/rfc9110.html#section-11.7.2), Proxy-Authorization.
- [RFC 7617](https://www.rfc-editor.org/rfc/rfc7617.html), The 'Basic' HTTP Authentication Scheme: why the password is readable on the network without TLS.
- [RFC 9110, section 15.5.4](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.4), 403 Forbidden, and [section 15.6.4](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.6.4), 503 Service Unavailable.
- [RFC 1918](https://www.rfc-editor.org/rfc/rfc1918.html), Address Allocation for Private Internets, and [RFC 6598](https://www.rfc-editor.org/rfc/rfc6598.html), the shared address space `100.64.0.0/10`: the default `ALLOWED_CLIENTS`.
- IANA special-purpose address registries for [IPv4](https://www.iana.org/assignments/iana-ipv4-special-registry/iana-ipv4-special-registry.xhtml) and [IPv6](https://www.iana.org/assignments/iana-ipv6-special-registry/iana-ipv6-special-registry.xhtml): which addresses are global.
- [Python `ipaddress`](https://docs.python.org/3/library/ipaddress.html): the proxy uses its `is_global` to judge a destination.

Back to the [documentation index](README.md).
