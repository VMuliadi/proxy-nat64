# Ansible improvement plan

Work plan for the security and performance review of `ansible/` on 2026-12-23. ## Status on 2026-12-23

The owner accepted the defaults for D1, D2 and D3.

| Phase | State |
| --- | --- |
| 0 Safe starting point | Done |
| 1 Security | Done |
| 2 CI and faster tests | 2.1 to 2.5 done. 2.6 open. |
| 3 Faster runs | 3.1 and 3.2 done, targets met. The 5 s limit was not tried with IPv4 packets really dropped. 3.3 not needed. |
| 4 Documentation and release | 4.1, 4.2 and 4.4 done, released as 0.1.0. 4.3 open: no test with real systemd yet. |

Measured afterwards with `tests/bench.sh`: `start` again 36.0 s, `status` 17.3 s, `stop` 22.3 s. `lan-on` became slower, 17.0 s instead of 14.4 s, because of the added checks.

Running eight playbook tests in parallel took 90 s instead of 125 s on the Pi.

The oldest accepted version is `ansible-core` 2.16. CI tests it on Python 3.12.

Every finding was checked again before it went into this plan. Some did not hold up: see [Changed or dropped](#changed-or-dropped-after-checking).

## Baseline

Measured on the Raspberry Pi (4 cores, ansible-core 2.22.1) with a throwaway home folder, stand-ins for `systemctl` and `curl`, and three services in `PROXY_SERVICES`. Real network checks and service restarts come on top.

| Command | Seconds | Tasks |
| --- | --- | --- |
| `check-config` | 8.4 | 12 |
| `lan-on` | 14.4 | 21 |
| `install` | 19.5 | 19 |
| `start`, first time | 35.7 | 41 |
| `start`, again | 43.7 | 44 |
| `status` | 23.3 | 21 |
| `stop` with `force=true` | 26.6 | 24 |

A loop over three items takes about 2.7 s, so each item costs about 0.9 s. Starting the proxy program costs only 0.35 s. The way to make runs faster is to run fewer tasks and loop items.

The full test suite takes about 13.5 minutes.

## Decisions needed from the owner

Each has a default that is used until the owner says otherwise.

| # | Decision | Default |
| --- | --- | --- |
| D1 | Should `lan-on` refuse when `PROXY_AUTH` is empty? This breaks the current documented use. | Yes, with `-e no_auth=true` to override |
| D2 | Run the playbook tests on Python 3.8 too? | No. Test the proxy on 3.8 and 3.13, the playbook on 3.13 only |
| D3 | Add `pytest` and `pytest-xdist` as development tools? | Yes, for the playbook tests only |

## Order of work

| Phase | Content | Depends on |
| --- | --- | --- |
| 0 | Safe starting point | |
| 1 | Security fixes | 0 |
| 2 | CI and faster tests | 0 |
| 3 | Faster runs | 1, because both edit `on.yml` and `off.yml` |
| 4 | Documentation and release | 1, 2, 3 |

Make one commit per task, so each can be reverted alone. While working, run only the affected test class. Run `make lint test` at the end of each phase.

## Phase 0: Safe starting point

| # | Task | Done when |
| --- | --- | --- |
| 0.1 | Commit the current playbook work on `skeleton`. It is uncommitted, so there is nothing to go back to. | `git status` is clean |
| 0.2 | Push and let CI run once. It has never run the playbook. | The result of both CI jobs is known |
| 0.3 | Add `tests/bench.sh`: runs the commands in the baseline table with the same stand-ins and prints the seconds. | It gives numbers close to the table |

## Phase 1: Security

### 1.1 Refuse an open proxy on the LAN without a password (high)

**Problem:** `lan-on` binds `0.0.0.0` even when `PROXY_AUTH` is empty. By default every client in the private ranges and `100.64.0.0/10` can then use the proxy and read `/metrics`.

**Change:** in `tasks/lan.yml`, before anything is written:

```yaml
- name: Require a password for LAN access
  ansible.builtin.assert:
    that: auth_on | bool or no_auth | default(false) | bool
    fail_msg: >-
      PROXY_AUTH is empty, so every client in ALLOWED_CLIENTS could use the proxy.
      Set PROXY_AUTH in {{ config_file }}, or add -e no_auth=true.
    quiet: true
  when: proxy_action == 'lan-on'
```

`no_auth` is separate from `force`, which already means "IPv4 is still down".

**Limit:** setting `PROXY_BIND=0.0.0.0` by hand and running `start` is not covered. That is a deliberate edit.

**Tests:** `lan-on` without a password fails and leaves the settings file unchanged; it works with `PROXY_AUTH`, and with `no_auth=true`. Update `Lan.test_switching_keeps_other_settings`.

### 1.2 Create the settings file as private (medium)

**Problem:** confirmed. `lan-on` with no settings file creates it with mode `0644` (umask 022). A password added later is readable by other users until `check-config` or `start` refuses it.

**Change:** in `tasks/set_config.yml`, before `lineinfile`:

```yaml
- name: Create the settings file, unless there is one
  ansible.builtin.copy:
    dest: "{{ config_file }}"
    content: ""
    mode: "0600"
    force: false
```

Then set `create: false` on `lineinfile`. An existing file keeps its own mode, and a linked file stays linked.

**Tests:** `lan-on` without a file gives `0600`; a file with `0640` stays `0640`; a symlink stays a symlink.

### 1.3 Close the moment when password files are readable (medium)

**Problem:** for a new file, `copy` first applies the umask mode (`0644` with umask 022) and then `0600`. The folders are `0755`, so another local user could read the file in between. This matters only when the proxy URL holds a password: `PROXY_AUTH` is set, loopback is not in `PROXY_AUTH_EXEMPT`, and the home folder is open to others.

**Change:** in user mode, use `0700` instead of `omit` for `environment.d` (`tasks/write_global.yml`) and the `*.service.d` folders (`tasks/on.yml`). Leave `~/.config` alone. The shell file `ipv6-proxy.env` lies directly in `~/.config`, so first create it empty with `0600` and `force: false`, as in 1.2. System files never hold a password and stay `0755`.

**Tests:** after `start` in user mode both kinds of folder are `0700` and all three kinds of file are `0600`.

### 1.4 Check `NO_PROXY_LIST` (low)

**Problem:** confirmed. The value `x" "LD_PRELOAD=/tmp/evil.so` adds `LD_PRELOAD` to every routed service. Only someone who can edit the settings file can do this, so it is mainly protection against mistakes.

**Change:** add a check to `tasks/check_config.yml`, with `ignore_errors: true` and a line in the final assert like the others:

```yaml
- name: Check the no-proxy list
  ansible.builtin.assert:
    that: no_proxy_list is match('^[][A-Za-z0-9.,:/_* -]*$')
    fail_msg: "NO_PROXY_LIST: only names, addresses and networks, separated by commas"
    quiet: true
  register: no_proxy_ok
  ignore_errors: true
```

**Tests:** the value above is refused and no drop-in is written; the default list and `[::1]` pass.

### 1.5 Keep `force` from blocking `uninstall` (low)

**Problem:** `tasks/uninstall.yml` passes `force: true` to `off.yml`, but extra variables always win. `cmd=uninstall -e force=false` therefore stops while IPv4 is down.

**Change:** pass `skip_ipv4_check: true` instead. The condition in `off.yml` becomes `not (skip_ipv4_check | default(false) or force | default(false) | bool)`.

**Tests:** `uninstall` with `force=false` succeeds with IPv4 down.

### 1.6 Isolate the Python calls (low)

**Problem:** `python3 ipv6-connect-proxy.py` also imports from the folder of the program. A planted `json.py` in the checkout would run, as root in system mode.

**Change:** use `[python3, -I, ...]` in `proxy_cli`. The program needs only the standard library. State in `SECURITY.md` that the checkout must be writable only by root or the person running the playbook: root runs the playbook itself from there, so `-I` alone does not protect a shared checkout.

**Tests:** the existing suite passes; a `json.py` that raises, placed next to a copy of the program, is not loaded.

### 1.7 Limit `proxy_root` (low)

**Problem:** `proxy_root` skips the root check and the unit reload, and is accepted without any check.

**Change:** accept it only with `system=true` and an absolute path other than `/`. Correct its comment: `make install-system DESTDIR=...` uses it too, so it is not only a test hook.

**Tests:** a relative path, `/`, and use without `system=true` are refused; `test_platforms.py` still passes.

## Phase 2: CI and faster tests

| # | Task | Done when |
| --- | --- | --- |
| 2.1 | Add `requirements-dev.txt` with exact versions. Start from the tested `ansible-core==2.22.1` and `ansible-lint==26.11.1`; add `ruff` and `prometheus-client`. Use it in `ci.yml`. | CI installs only from this file |
| 2.2 | Pin the GitHub Actions to commit hashes, with the version in a comment. | No `uses:` line refers to a tag |
| 2.3 | Split the CI job (D2): the proxy tests on Python 3.8 and 3.13; the playbook tests and lint on 3.13. Python 3.8 would get a much older `ansible-core` that was never tested. The playbook classes are those based on `Sandbox`. | Both jobs pass |
| 2.4 | Check `ansible_version.full` at the top of the playbook. Use the oldest version that CI has really tested as the minimum. | An older version gives a clear message |
| 2.5 | Run the playbook tests in parallel (D3) with `pytest -n auto`. Each has its own home folder, so they do not share files. Keep the proxy tests one after another: they depend on timing. | Three runs in a row pass, and the time is recorded here |
| 2.6 | Make the CI jobs required checks on `main`. There are none now. | A pull request with a failing test cannot be merged |

## Phase 3: Faster runs

### 3.1 Shorten the direct network checks

**Problem:** `status` runs four `curl` checks one after another with 15 s each: up to 60 s. IPv4 being down is the normal case for this tool, so a silent IPv4 path costs the full 15 s every time.

**Change:** add `--connect-timeout 5` to the direct checks in `status.yml` and `off.yml`. Do **not** add it to the checks through the proxy: `curl` counts the wait for the proxy's reply as connecting, and the proxy may need 10 s for IPv6, 3 s for IPv4 and 5 s per NAT64 gateway. A short limit would report a working proxy as broken.

Run the four checks at the same time with `async` only if `status` is still too slow, because collecting the results adds about 0.9 s per check.

**Done when:** with IPv4 packets dropped, the direct IPv4 check ends in about 5 s.

### 3.2 Fewer tasks and loop items

| # | File | Change | Saves, with N services |
| --- | --- | --- | --- |
| a | `routed.yml` | One `find` for `ipv6-proxy.conf` with `recurse: true` and `depth: 2`, instead of a `stat` per folder | N items |
| b | `on.yml`, `remove_dropins.yml` | Remove drop-ins only for services no longer in `PROXY_SERVICES`. The others are overwritten anyway. Pass the list as a variable; `off` still removes all. | 2N items on a repeated `start` |
| c | `status.yml` | One `systemctl is-active a b c`, and one `systemctl show -p ActiveState,UnitFileState` for the proxy | N items |
| d | `off.yml`, `global_off.yml` | One `daemon-reload`, after both the environment files and the drop-ins are gone | 1 task |

For **c**, skip the call when there are no services, and match the output lines to the services by position.

Keep both reloads in `on.yml`. The global variables are written only after the proxy has restarted. Merging the reloads would point every program at the proxy even if it failed to start, to save about 1 s.

**Targets, three services, same stand-ins:**

| Command | Now | Target |
| --- | --- | --- |
| `start`, again | 43.7 s | 36 s |
| `status` | 23.3 s | 20 s |
| `stop` | 26.6 s | 24 s |

**Tests:** a service dropped from `PROXY_SERVICES` loses its drop-in and is restarted; a service that stays keeps other files in its `.d` folder; `status` shows the right state for a mix of running and stopped services.

### 3.3 Optional, only if the targets are missed

- Let `--dump-settings` also return the setting errors and the local proxy URL. This removes two tasks from `start`, but it must still work with invalid settings, because `stop` depends on that.
- Restart all routed services with one `systemctl restart a b c`. This saves N-1 items, but the exit code no longer says which service failed. The message per service must be kept.

## Phase 4: Documentation and release

| # | Task | Done when |
| --- | --- | --- |
| 4.1 | `README.md`, `INSTALL.md`, `SECURITY.md`: `lan-on` needs a password or `no_auth=true`, including the Prometheus section | Every `lan-on` example works as written |
| 4.2 | `CHANGELOG.md`: mark 1.1 as a breaking change | The entry says how to keep the old behaviour |
| 4.3 | Try `install`, `start`, `status`, `stop` and `uninstall` with real systemd in user mode, and in system mode on a spare machine. All tests so far use stand-ins. | The results are written here |
| 4.4 | Raise `VERSION` and open a pull request to `main` | CI passes and it is merged |

## Risks

| Risk | Answer |
| --- | --- |
| 1.1 breaks an existing LAN setup | `lan-on` is only needed to switch; a proxy already listening on the LAN keeps doing so. The error names both ways out. |
| 1.3 changes the mode of an existing `environment.d` folder | Only the same user's systemd reads it. Reverting is one `chmod`. |
| 1.4 refuses a list that worked before | The message names the setting, and nothing is changed. |
| 3.2b leaves an old drop-in behind | The test for a dropped service covers it. |

## Changed or dropped after checking

| Review item | Result |
| --- | --- |
| Replace `include_tasks` with `import_tasks` | **Dropped.** Tried on a copy: `start` took 36.0 s instead of 35.7 s, `status` 24.3 s instead of 23.3 s. No gain. |
| Allow `proxy_root` only when a test variable is set | **Changed** to 1.7. It would break `make install-system DESTDIR=...`. |
| Run the installed program instead of the checkout in system mode, with absolute paths | **Changed** to 1.6. Root runs the playbook from the same checkout, so it would add little. |
| One `daemon-reload` in `on` | **Dropped.** See 3.2. Kept for `off`. |
| `NO_PROXY_LIST` can add directives | **Corrected.** It can add environment variables, not other directives. |
| `--connect-timeout` on all checks | **Changed** to the direct checks only. See 3.1. |
| Merge the small `file` and `copy` loops | **Dropped.** The `file` and `copy` modules take one path each. |
