# Request handling

Every request passes [access control](access-control.md) first. The proxy then picks a route as in [Choosing a route](routing.md). The three cases below show the result.

## HTTPS site with IPv6

The common case. The client asks for a tunnel with `CONNECT`. The proxy resolves the name, connects over IPv6 and answers `200`. From then on it only copies bytes: the content stays encrypted between the client and the site, and the proxy cannot read it. When the connection ends, the proxy logs the route, the byte counts and the duration.

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant D as DNS resolver
    participant S as Site with IPv6
    C->>P: CONNECT site:443
    P->>P: Check client IP against ALLOWED_CLIENTS
    P->>D: Resolve site
    D-->>P: IPv6 and IPv4 addresses
    P->>P: Check that the address is allowed
    P->>S: Connect over IPv6
    S-->>P: Connected
    P-->>C: 200 Connection Established
    C->>S: Encrypted request, passed through unread
    S-->>C: Encrypted response
    P->>P: Log route v6, bytes and time
```

## IPv4-only site while IPv4 is down

The case this project exists for. The site has no IPv6 address and the direct IPv4 path is dead. The first request waits 3 seconds for IPv4 and then marks it down; later requests skip that wait for 60 seconds. The proxy then builds a [NAT64 address](routing.md#nat64-addresses) and connects to the gateway over IPv6. The gateway makes the IPv4 connection to the site. If every gateway fails, the client gets `502`.

HTTPS content stays encrypted through the gateway. The gateway does see the destination address.

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant G as NAT64 gateway
    participant S as IPv4-only site
    C->>P: CONNECT site:443
    P->>P: Resolve site, only IPv4 addresses found
    alt IPv4 not yet marked down
        P--xS: Connect over IPv4, times out after 3 s
        P->>P: Mark IPv4 down for 60 s
    else IPv4 marked down
        P->>P: Skip direct IPv4
    end
    P->>P: Combine gateway prefix and IPv4 address
    P->>G: Connect over IPv6
    alt Gateway works
        G->>S: Connect over IPv4
        S-->>G: Connected
        G-->>P: Connected
        P-->>C: 200 Connection Established
        C->>S: Encrypted request, through proxy and gateway
        S-->>C: Encrypted response
    else Every gateway fails
        P-->>C: 502 Bad Gateway
    end
```

## Plain HTTP request

For `http://` there is no tunnel. The proxy rewrites the request line from the full URL to the path, removes the proxy headers, and adds `Connection: close`, so each connection carries one request. The route is chosen as for HTTPS. Plain HTTP content is visible to the proxy and to the NAT64 gateway.

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant S as Site
    C->>P: GET http://site/page
    P->>P: Rewrite to GET /page, remove proxy headers
    P->>S: Connect by v6, v4 or nat64
    P->>S: GET /page with Connection: close
    S-->>P: Response
    P-->>C: Response
    P->>P: Close connection and log
```

## References

- [RFC 9110, section 9.3.6](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.3.6), CONNECT: the tunnel used for HTTPS.
- [RFC 9112, section 3.2.2](https://www.rfc-editor.org/rfc/rfc9112.html#section-3.2.2), absolute-form: the full URL a client sends to a proxy for plain HTTP.
- [RFC 9110, section 7.6.1](https://www.rfc-editor.org/rfc/rfc9110.html#section-7.6.1), Connection: the headers a proxy must remove, and `Connection: close`.
- [RFC 9110, section 15.6.3](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.6.3), 502 Bad Gateway.
- [RFC 8446](https://www.rfc-editor.org/rfc/rfc8446.html), TLS 1.3: the encryption that passes through the tunnel unread.
- [RFC 6146](https://www.rfc-editor.org/rfc/rfc6146.html), Stateful NAT64 and [RFC 6052, section 2.2](https://www.rfc-editor.org/rfc/rfc6052.html#section-2.2), IPv4-Embedded IPv6 Address Format: the gateway and its addresses.

Back to the [documentation index](README.md).
