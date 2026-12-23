# Installs for the current user. See INSTALL.md.
BINDIR = $(HOME)/.local/bin
CONFDIR = $(if $(XDG_CONFIG_HOME),$(XDG_CONFIG_HOME),$(HOME)/.config)
UNITDIR = $(CONFDIR)/systemd/user
CONFIG = $(CONFDIR)/ipv6-proxy.conf
UNITS = ipv6-connect-proxy.service ipv6-proxy-watch.service ipv6-proxy-watch.timer
SHELL_FILES = ipv6-proxy
PY_FILES = ipv6-connect-proxy.py tests

.PHONY: install uninstall test lint

install:
	install -Dm755 ipv6-connect-proxy.py $(BINDIR)/ipv6-connect-proxy.py
	install -Dm755 ipv6-proxy $(BINDIR)/ipv6-proxy
	mkdir -p $(UNITDIR)
	install -m644 $(addprefix systemd/,$(UNITS)) $(UNITDIR)/
	test -e $(CONFIG) || install -m600 ipv6-proxy.conf.example $(CONFIG)
	-systemctl --user daemon-reload

uninstall:
	-test ! -x $(BINDIR)/ipv6-proxy || $(BINDIR)/ipv6-proxy off --force
	rm -f $(BINDIR)/ipv6-proxy $(BINDIR)/ipv6-connect-proxy.py
	rm -f $(addprefix $(UNITDIR)/,$(UNITS))
	-systemctl --user daemon-reload
	@echo "kept: $(CONFIG)"

test:
	python3 -m unittest discover -s tests -v

lint:
	shellcheck $(SHELL_FILES)
	ruff check $(PY_FILES)
