# Sequence diagrams

Step-by-step view of the main situations. See [architecture.md](architecture.md) for the components and rules behind them.

## 1. HTTPS site with IPv6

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

## 2. IPv4-only site while IPv4 is down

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

## 3. Plain HTTP request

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

## 4. Refused requests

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

## 5. Turning the proxy on

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant X as ipv6-proxy script
    participant M as systemd user manager
    participant P as Proxy service
    participant V as Services in PROXY_SERVICES
    U->>X: ipv6-proxy on
    X->>X: Read ipv6-proxy.conf
    X->>X: Write a drop-in for each service
    X->>M: Reload units
    X->>M: Enable and restart proxy
    M->>P: Start
    X->>M: Enable watch timer
    X->>M: Set proxy variables for the session
    X->>M: Restart listed services
    M->>V: Restart with proxy variables
    V->>P: Outbound traffic now uses the proxy
    X-->>U: Result of each restart
```

## 6. Auto-revert when IPv4 returns

```mermaid
sequenceDiagram
    autonumber
    participant T as Watch timer
    participant X as ipv6-proxy watch
    participant I as Internet over IPv4
    participant M as systemd user manager
    loop Every 5 minutes, until 3 successes in a row
        T->>X: Run check
        X->>I: Request CHECK_URL directly
        I-->>X: Response, or no answer
        X->>X: Success adds 1, failure resets to 0
    end
    X->>M: Remove proxy variables and drop-ins
    X->>M: Restart routed services without the proxy
    Note over X: The result is saved in revert.log
    alt No LAN client in the last 24 h
        X->>M: Stop proxy and timer
    else LAN client in the last 24 h
        X->>X: Start draining, proxy keeps running
        loop Every 5 minutes, until 24 h without a LAN client
            T->>X: Check the proxy log
        end
        X->>M: Stop proxy and timer
    end
```

## 7. LAN client with a password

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

## 8. SOCKS5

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
