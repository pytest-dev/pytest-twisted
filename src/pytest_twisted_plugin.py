"""Load pytest-twisted's hooks only when Twisted is installed."""

import pkgutil
import sys
from types import ModuleType
import warnings

import pytest


try:
    import twisted  # noqa: F401
except ImportError as error:
    if sys.version_info[0] == 2:
        if pkgutil.find_loader("twisted") is not None:
            raise
    elif not isinstance(error, ModuleNotFoundError) or error.name != "twisted":
        raise

    _INSTALL_TWISTED = "Install Twisted to use pytest-twisted."

    try:
        _STRING_TYPE = basestring
    except NameError:
        _STRING_TYPE = str

    def pytest_addoption(parser):
        parser.getgroup("twisted").addoption("--reactor")

    def pytest_configure(config):
        plugins = config.getoption("plugins", ()) or ()
        requested = any(name.strip() == "twisted" for name in plugins)
        if requested or config.getoption("reactor") is not None:
            raise pytest.UsageError(_INSTALL_TWISTED)

    def pytest_plugin_registered(plugin):
        if not isinstance(plugin, ModuleType):
            return
        if plugin.__name__.rsplit(".", 1)[-1] != "conftest":
            return
        declared = getattr(plugin, "pytest_plugins", ())
        if isinstance(declared, _STRING_TYPE):
            declared = declared.split(",")
        if isinstance(declared, (list, tuple)) and "twisted" in declared:
            raise pytest.UsageError(_INSTALL_TWISTED)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection():
        notice = "Twisted is not installed, so pytest-twisted is inactive."
        message = "{} {}".format(notice, _INSTALL_TWISTED)
        warning = getattr(pytest, "PytestWarning", UserWarning)
        try:
            warnings.warn(message, warning)
        except warning:
            # A warnings-as-errors policy should not stop unrelated suites.
            sys.stderr.write(message + "\n")
else:
    import pytest_twisted

    pytest_addoption = pytest_twisted.pytest_addoption
    pytest_configure = pytest_twisted.pytest_configure
    pytest_unconfigure = pytest_twisted.pytest_unconfigure
    pytest_fixture_setup = pytest_twisted.pytest_fixture_setup
    pytest_pyfunc_call = pytest_twisted.pytest_pyfunc_call
    twisted_greenlet = pytest_twisted.twisted_greenlet
