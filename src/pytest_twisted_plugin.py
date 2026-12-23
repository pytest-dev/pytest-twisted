"""pytest11 entry point for pytest-twisted.

pytest imports this module for every session when the plugin is installed.
Load the existing hooks when Twisted imports. Stay inactive when Twisted is
absent so unrelated pytest sessions can run. Surface the original error when
Twisted is present but broken.
"""

import os
import pkgutil
import sys
import warnings

import pytest

_INACTIVE_NOTICE = (
    "Twisted is not installed, so pytest-twisted is inactive. "
    "Install Twisted to enable Twisted test support."
)
_REQUIRES_TWISTED = (
    "pytest-twisted requires Twisted. Install Twisted to use this plugin."
)
_REQUESTED_NAMES = (
    "twisted",
    "pytest_twisted",
    "pytest_twisted_plugin",
)

try:
    _STRING_TYPES = basestring
except NameError:
    _STRING_TYPES = str

try:
    _MISSING_MODULE_ERROR = ModuleNotFoundError
except NameError:
    _MISSING_MODULE_ERROR = None


def _twisted_import_means_absent(exc):
    """Return True when an import failure means Twisted itself is missing."""
    if _MISSING_MODULE_ERROR is not None:
        missing_name = getattr(exc, "name", None)
        is_missing_error = isinstance(exc, _MISSING_MODULE_ERROR)
        return is_missing_error and missing_name == "twisted"

    # Python 2.7 ImportError has no module name. Look Twisted up only after
    # the import has already failed.
    try:
        loader = pkgutil.find_loader("twisted")
    except ImportError:
        return False
    return loader is None


try:
    import twisted  # noqa: F401
except ImportError as _twisted_import_error:
    if not _twisted_import_means_absent(_twisted_import_error):
        raise
    _TWISTED_AVAILABLE = False
else:
    _TWISTED_AVAILABLE = True


if _TWISTED_AVAILABLE:
    import pytest_twisted as _pytest_twisted

    pytest_addoption = _pytest_twisted.pytest_addoption
    pytest_configure = _pytest_twisted.pytest_configure
    pytest_unconfigure = _pytest_twisted.pytest_unconfigure
    pytest_fixture_setup = _pytest_twisted.pytest_fixture_setup
    pytest_pyfunc_call = _pytest_twisted.pytest_pyfunc_call
    twisted_greenlet = _pytest_twisted.twisted_greenlet
else:

    def _plugin_names(value):
        if value is None:
            return []
        if isinstance(value, _STRING_TYPES):
            return [
                name.strip()
                for name in value.split(",")
                if name and name.strip()
            ]
        try:
            names = list(value)
        except TypeError:
            return []
        return [
            name.strip()
            for name in names
            if isinstance(name, _STRING_TYPES) and name.strip()
        ]

    def _requested_plugin_names(config):
        names = []
        option = getattr(config, "option", None)
        names.extend(_plugin_names(getattr(option, "plugins", None)))
        names.extend(_plugin_names(os.environ.get("PYTEST_PLUGINS", "")))
        invocation = getattr(config, "invocation_params", None)
        names.extend(_plugin_names(getattr(invocation, "plugins", None)))
        return names

    def _declares_twisted(plugin):
        declared = _plugin_names(getattr(plugin, "pytest_plugins", None))
        for name in declared:
            if name in _REQUESTED_NAMES:
                return True
        return False

    def _is_conftest_plugin(plugin):
        path = getattr(plugin, "__file__", None)
        if not path:
            return False
        filename = os.path.basename(path)
        name, _extension = os.path.splitext(filename)
        return name == "conftest"

    def _explicit_twisted_request(config):
        for name in _requested_plugin_names(config):
            if name in _REQUESTED_NAMES:
                return True

        manager = getattr(config, "pluginmanager", None)
        get_plugins = None
        if manager is not None:
            get_plugins = getattr(manager, "get_plugins", None)
            if get_plugins is None:
                get_plugins = getattr(manager, "getplugins", None)
        if get_plugins is not None:
            for plugin in get_plugins():
                if _is_conftest_plugin(plugin) and _declares_twisted(plugin):
                    return True

        getoption = getattr(config, "getoption", None)
        if getoption is None:
            return False
        try:
            reactor = getoption("reactor")
        except (ValueError, AttributeError):
            reactor = getattr(
                getattr(config, "option", None),
                "reactor",
                None,
            )
        return reactor is not None

    def _emit_inactive_notice(config):
        """Show one filterable notice that Twisted hooks stay inactive."""
        warning_type = getattr(pytest, "PytestWarning", UserWarning)
        warning = warning_type(_INACTIVE_NOTICE)
        issue = getattr(config, "issue_config_time_warning", None)
        try:
            if issue is not None:
                issue(warning, stacklevel=2)
            else:
                warnings.warn(warning, stacklevel=2)
        except warning_type:
            # filterwarnings=error turns the notice into an exception. Keep
            # the session running and still print the notice.
            reporter = None
            manager = getattr(config, "pluginmanager", None)
            if manager is not None:
                getter = getattr(manager, "get_plugin", None)
                if getter is None:
                    getter = getattr(manager, "getplugin", None)
                if getter is not None:
                    reporter = getter("terminalreporter")
            if reporter is not None:
                reporter.write_line(_INACTIVE_NOTICE)
                return
            stream = sys.stderr
            if stream is not None:
                stream.write(_INACTIVE_NOTICE + "\n")

    def pytest_plugin_registered(plugin, manager):
        """Fail when a conftest pytest_plugins entry requests Twisted."""
        del manager
        if _is_conftest_plugin(plugin) and _declares_twisted(plugin):
            raise pytest.UsageError(_REQUIRES_TWISTED)

    def pytest_addoption(parser):
        """Register --reactor so an explicit request can fail clearly."""
        group = parser.getgroup("twisted")
        group.addoption(
            "--reactor",
            default=None,
            choices=("default", "qt5reactor", "qt6reactor", "asyncio"),
        )

    def pytest_configure(config):
        """Keep Twisted hooks inactive, or fail if the suite asked for them."""
        if _explicit_twisted_request(config):
            raise pytest.UsageError(_REQUIRES_TWISTED)
        _emit_inactive_notice(config)
