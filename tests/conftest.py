import pytest


@pytest.fixture(scope="session", autouse=True)
def plain_pytest():
    """The pytest runs that gichul starts need no plugins, and loading pytest-xdist in each of them takes time."""
    with pytest.MonkeyPatch.context() as m:
        m.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
        yield
