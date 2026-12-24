# Protocols and limits

One port serves HTTP `CONNECT`, plain HTTP, SOCKS5 and `GET /health`; the first byte tells SOCKS5 apart. A silent connection is closed after `IDLE_TIMEOUT`. When stopped, the proxy refuses new connections and gives open ones `SHUTDOWN_GRACE` seconds. With `auto` in `NAT64_PREFIXES` the proxy looks up `ipv4only.arpa` and tries the network's own gateway first.

## SOCKS5

A SOCKS5 client first offers its login methods, and the proxy chooses one. If a password is needed, the client sends a user name and password, checked against `PROXY_AUTH`. The client then names the host and port. From there the request is treated like an HTTP `CONNECT`: the same port and destination rules, and the same routes. Only `CONNECT` is supported; SOCKS UDP and `BIND` are not.

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant P as Proxy
    participant S as Site
    C->>P: Version 5, offered methods
    P-->>C: Chosen method
    opt Password needed
        C->>P: User name and password
        P-->>C: Accepted or refused
    end
    C->>P: CONNECT host and port
    P->>P: Same port and destination rules as HTTP
    P->>S: Connect by v6, v4 or nat64
    P-->>C: Success or error code
    C->>S: Data, passed through unread
```

## References

- [RFC 1928](https://www.rfc-editor.org/rfc/rfc1928.html), SOCKS Protocol Version 5.
- [RFC 1929](https://www.rfc-editor.org/rfc/rfc1929.html), Username/Password Authentication for SOCKS V5.
- [RFC 7050](https://www.rfc-editor.org/rfc/rfc7050.html), Discovery of the IPv6 Prefix Used for IPv6 Address Synthesis: the `ipv4only.arpa` lookup behind `auto`.
- [RFC 8880](https://www.rfc-editor.org/rfc/rfc8880.html), Special Use Domain Name 'ipv4only.arpa'.
- [RFC 6147](https://www.rfc-editor.org/rfc/rfc6147.html), DNS64: the resolver feature that the lookup depends on.

Back to the [documentation index](README.md).
