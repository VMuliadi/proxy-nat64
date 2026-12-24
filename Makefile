# Shortcuts. install and uninstall run the playbook: see INSTALL.md.
PLAYBOOK = ansible-playbook playbooks/ipv6-proxy.yml
SYSTEM = -e system=true $(if $(DESTDIR),-e proxy_root=$(DESTDIR))
PY_FILES = ipv6-connect-proxy.py tests

.PHONY: install uninstall install-system uninstall-system test test-proxy test-playbook lint

install:
	$(PLAYBOOK) -e cmd=install

uninstall:
	$(PLAYBOOK) -e cmd=uninstall

# System-wide, as root. The units expect the program in /usr/local/bin.
install-system:
	$(PLAYBOOK) $(SYSTEM) -e cmd=install

uninstall-system:
	$(PLAYBOOK) $(SYSTEM) -e cmd=uninstall

test: test-proxy test-playbook

# one after another: they depend on timing
test-proxy:
	SKIP_PLAYBOOK=1 python3 -m unittest discover -s tests -v

test-playbook:
	python3 -m pytest -q -n auto tests

lint:
	ruff check $(PY_FILES)
	ansible-lint roles playbooks ansible
