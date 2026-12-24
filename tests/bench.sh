#!/bin/bash
# Time the main playbook commands in a throwaway home, with systemctl and curl replaced.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -r "$tmp"' EXIT
mkdir -p "$tmp/home/.config" "$tmp/stub"
# systemd_service reads 'show' to see that the unit exists
printf '#!/bin/sh\ncase " $* " in *" show "*) printf "LoadState=loaded\\nActiveState=active\\n" ;; esac\n' > "$tmp/stub/systemctl"
printf '#!/bin/sh\nprintf 000\n' > "$tmp/stub/curl"
chmod +x "$tmp"/stub/*
unset XDG_CONFIG_HOME XDG_STATE_HOME
export HOME="$tmp/home" XDG_RUNTIME_DIR="$tmp" PATH="$tmp/stub:$PATH" TIMEFORMAT=%1R

run() {
    printf '%-24s' "$*"
    local args=()
    for a in "$@"; do args+=(-e "$a"); done
    time ansible-playbook playbooks/ipv6-proxy.yml "${args[@]}" > "$tmp/out" 2>&1 || { cat "$tmp/out"; exit 1; }
}

run cmd=check-config
run cmd=lan-on no_auth=true
run cmd=lan-off
rm "$HOME/.config/ipv6-proxy.conf"
run cmd=install
echo 'PROXY_SERVICES=a b c' >> "$HOME/.config/ipv6-proxy.conf"
run cmd=start
run cmd=start
run cmd=status
run cmd=stop force=true
