# Running without systemd

The proxy is one Python file and runs on its own. The Ansible playbook needs systemd, so on other hosts there is no `start` or `stop`: you start the proxy, point programs at it, and stop it yourself when IPv4 returns.

## Any Unix host

```bash
PROXY_PORT=18118 python3 ipv6-connect-proxy.py
```

Settings are the environment variables in [ipv6-proxy.conf.example](../ipv6-proxy.conf.example). Those under "Playbook" have no effect. Check them with `python3 ipv6-connect-proxy.py --check-config`.

## macOS

Not tested on a Mac. The sample needs `/usr/bin/python3` from the Xcode command line tools.

```bash
sudo install -m755 ipv6-connect-proxy.py /usr/local/bin/
cp contrib/macos/local.ipv6-proxy.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/local.ipv6-proxy.plist
```

Point the system at it, replacing `Wi-Fi` with your network service:

```bash
networksetup -setwebproxy Wi-Fi 127.0.0.1 18118
networksetup -setsecurewebproxy Wi-Fi 127.0.0.1 18118
```

To undo:

```bash
networksetup -setwebproxystate Wi-Fi off
networksetup -setsecurewebproxystate Wi-Fi off
launchctl unload ~/Library/LaunchAgents/local.ipv6-proxy.plist
rm ~/Library/LaunchAgents/local.ipv6-proxy.plist
```

Terminal programs ignore the system setting. Set `HTTPS_PROXY` and `HTTP_PROXY` to `http://127.0.0.1:18118` for them.

## References

- [Apple: Creating Launch Daemons and Agents](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html): the `launchd` sample.
- [Apple: About networksetup](https://support.apple.com/guide/remote-desktop/about-networksetup-apdd0c5a2d5/mac).
- [curl: proxy environment variables](https://everything.curl.dev/usingcurl/proxies/env.html).
