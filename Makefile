# Installs for the current user. See INSTALL.md.
BINDIR = $(HOME)/.local/bin
CONFDIR = $(if $(XDG_CONFIG_HOME),$(XDG_CONFIG_HOME),$(HOME)/.config)
UNITDIR = $(CONFDIR)/systemd/user
LOGDIR = $(HOME)/.local/state/ipv6-proxy
CONFIG = $(CONFDIR)/ipv6-proxy.conf
UNITS = ipv6-connect-proxy.service ipv6-proxy-watch.service ipv6-proxy-watch.timer
SHELL_FILES = ipv6-proxy
PY_FILES = ipv6-connect-proxy.py tests

SYSBIN = $(DESTDIR)/usr/local/bin
SYSUNITS = $(DESTDIR)/etc/systemd/system
SYSCONFIG = $(DESTDIR)/etc/ipv6-proxy.conf

.PHONY: install uninstall install-system uninstall-system test lint

install:
	install -Dm755 ipv6-connect-proxy.py $(BINDIR)/ipv6-connect-proxy.py
	install -Dm755 ipv6-proxy $(BINDIR)/ipv6-proxy
	mkdir -p $(UNITDIR) $(LOGDIR)
	chmod 700 $(LOGDIR)
	install -m644 $(addprefix systemd/,$(UNITS)) $(UNITDIR)/
	test -e $(CONFIG) || install -m600 ipv6-proxy.conf.example $(CONFIG)
	-systemctl --user daemon-reload

uninstall:
	-test ! -x $(BINDIR)/ipv6-proxy || $(BINDIR)/ipv6-proxy off --force
	rm -f $(BINDIR)/ipv6-proxy $(BINDIR)/ipv6-connect-proxy.py
	rm -f $(addprefix $(UNITDIR)/,$(UNITS))
	-systemctl --user daemon-reload
	@echo "kept: $(CONFIG)"

# System-wide, as root. The units expect the programs in /usr/local/bin.
install-system:
	install -Dm755 ipv6-connect-proxy.py $(SYSBIN)/ipv6-connect-proxy.py
	install -Dm755 ipv6-proxy $(SYSBIN)/ipv6-proxy
	mkdir -p $(SYSUNITS)
	install -m644 systemd/system/ipv6-connect-proxy.service systemd/system/ipv6-proxy-watch.service systemd/ipv6-proxy-watch.timer $(SYSUNITS)/
	test -e $(SYSCONFIG) || install -m600 ipv6-proxy.conf.example $(SYSCONFIG)
	test -n "$(DESTDIR)" || systemctl daemon-reload

uninstall-system:
	test -n "$(DESTDIR)" || test ! -x $(SYSBIN)/ipv6-proxy || $(SYSBIN)/ipv6-proxy --system off --force
	rm -f $(SYSBIN)/ipv6-proxy $(SYSBIN)/ipv6-connect-proxy.py
	rm -f $(addprefix $(SYSUNITS)/,$(UNITS))
	test -n "$(DESTDIR)" || systemctl daemon-reload
	@echo "kept: $(SYSCONFIG)"

test:
	python3 -m unittest discover -s tests -v

lint:
	shellcheck $(SHELL_FILES)
	ruff check $(PY_FILES)
