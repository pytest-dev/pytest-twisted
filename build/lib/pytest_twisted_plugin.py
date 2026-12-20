"""pytest11 entry point for pytest-twisted.

pytest imports this module for every session when the plugin is installed.
The decision about Twisted is made once here: load the real plugin when
Twisted imports, stay inactive when Twisted is absent, and surface the
original error when Twisted is present but broken.
"""

import os
import pkgutil
import sys
import warnings

import pytest

try:
    _ModuleNotFoundError = ModuleNotFoundError
except NameError:
    _ModuleNotFoundError = None


def _twisted_import_means_absent(exc):
    """Return True when an import failure means Twisted itself is missing."""
    if _ModuleNotFoundError is not None:
        missing_name = getattr(exc, 'name', None)
        return isinstance(exc, _ModuleNotFoundError) and missing_name == (
            'twisted'
        )

    # Python 2.7 ImportError has no module name.  Look Twisted up only after
    # the import has already failed.
    try:
        loader = pkgutil.find_loader('twisted')
    except ImportError:
        return False
    return loader is None


def _twisted_available():
    """Import Twisted once.  Absent is optional; a broken install is not."""
    try:
        import twisted  # noqa: F401
    except ImportError as exc:
        if _twisted_import_means_absent(exc):
            return False
        raise
    return True


_TWISTED_AVAILABLE = _twisted_available()
_notice_emitted = False

_INACTIVE_NOTICE = (
    "Twisted is not installed, so pytest-twisted is inactive. "
    "Install Twisted to enable Twisted test support."
)
_REQUIRES_TWISTED = (
    "pytest-twisted requires Twisted. Install Twisted to use this plugin."
)
_REQUESTED_PLUGIN_NAMES = (
    'twisted',
    'pytest_twisted',
    'pytest_twisted_plugin',
)


if _TWISTED_AVAILABLE:
    import pytest_twisted as _pytest_twisted

    pytest_addoption = _pytest_twisted.pytest_addoption
    pytest_configure = _pytest_twisted.pytest_configure
    pytest_unconfigure = _pytest_twisted.pytest_unconfigure
    pytest_fixture_setup = _pytest_twisted.pytest_fixture_setup
    pytest_pyfunc_call = _pytest_twisted.pytest_pyfunc_call
    twisted_greenlet = _pytest_twisted.twisted_greenlet
else:

    def _names_from_plugin_spec(spec):
        if spec is None:
            return []
        if isinstance(spec, str):
            return [
                name.strip()
                for name in spec.split(",")
                if name and name.strip()
            ]
        try:
            names = list(spec)
        except TypeError:
            return []
        return [str(name).strip() for name in names if str(name).strip()]

    def _requested_plugin_names(config):
        names = []
        option = getattr(config, 'option', None)
        plugins = getattr(option, 'plugins', None) or []
        names.extend(plugins)
        env_plugins = os.environ.get('PYTEST_PLUGINS', "")
        if env_plugins:
            names.extend(env_plugins.split(","))
        return [name.strip() for name in names if name and name.strip()]

    def _pytest_plugins_request_twisted(plugin):
        declared = _names_from_plugin_spec(
            getattr(plugin, 'pytest_plugins', None),
        )
        for name in declared:
            if name in _REQUESTED_PLUGIN_NAMES:
                return True
        return False

    def _registered_plugins_request_twisted(config):
        manager = getattr(config, 'pluginmanager', None)
        if manager is None:
            return False
        get_plugins = getattr(manager, 'get_plugins', None)
        if get_plugins is None:
            get_plugins = getattr(manager, 'getplugins', None)
        if get_plugins is None:
            return False
        for plugin in get_plugins():
            if _pytest_plugins_request_twisted(plugin):
                return True
        return False

    def _explicit_twisted_request(config):
        for name in _requested_plugin_names(config):
            if name in _REQUESTED_PLUGIN_NAMES:
                return True
        if _registered_plugins_request_twisted(config):
            return True

        reactor = None
        getoption = getattr(config, 'getoption', None)
        if getoption is not None:
            try:
                reactor = getoption("reactor")
            except (ValueError, AttributeError):
                reactor = getattr(
                    getattr(config, 'option', None),
                    "reactor",
                    None,
                )
        else:
            reactor = getattr(getattr(config, 'option', None), "reactor", None)
        return reactor is not None

    def _report_notice(config, message):
        """Show the notice when a warning filter turns it into an error."""
        reporter = config.pluginmanager.get_plugin('terminalreporter')
        if reporter is not None:
            reporter.write_line(message)
            return
        # pytest_configure can run before the terminal reporter exists, and an
        # error warning filter means pytest will not print the warning itself.
        sys.__stderr__.write(message + "\n")
        sys.__stderr__.flush()

    def _emit_inactive_notice(config):
        """Show one notice that Twisted hooks will stay inactive."""
        global _notice_emitted
        if _notice_emitted:
            return
        # Record the notice first. warnings.warn raises PytestWarning when that
        # category is filtered as an error, and that must not skip this
        # assignment or leave pytest unable to finish configuring.
        _notice_emitted = True
        warning_type = getattr(pytest, 'PytestWarning', UserWarning)
        issue = getattr(config, 'issue_config_time_warning', None)
        try:
            if issue is not None:
                issue(warning_type(_INACTIVE_NOTICE), stacklevel=3)
            else:
                warnings.warn(
                    _INACTIVE_NOTICE,
                    warning_type,
                    stacklevel=2,
                )
        except warning_type:
            _report_notice(config, _INACTIVE_NOTICE)

    def pytest_plugin_registered(plugin, plugin_name=None, manager=None):
        """Fail when a conftest pytest_plugins entry requests Twisted."""
        if _pytest_plugins_request_twisted(plugin):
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
