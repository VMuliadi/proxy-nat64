"""pytest runs the playbook tests only: they are slow and can run in parallel. The proxy
tests depend on timing, so 'make test-proxy' runs them one after another with unittest."""
from test_script import Sandbox


def pytest_collection_modifyitems(items):
    items[:] = [i for i in items if i.cls and issubclass(i.cls, Sandbox)]
