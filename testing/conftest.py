import pytest

pytest_plugins = "pytester"

try:
    import pytest_twisted
except ImportError:
    pytest_twisted = None


if pytest_twisted is not None:

    @pytest.hookimpl(tryfirst=True)
    def pytest_configure(config):
        pytest_twisted._use_asyncio_selector_if_required(config=config)
