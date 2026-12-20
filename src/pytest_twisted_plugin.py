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

try:
    _STRING_TYPES = basestring
except NameError:
    _STRING_TYPES = str


def _twisted_import_means_absent(exc):
    """Return True when an import failure means Twisted itself is missing."""
    if _ModuleNotFoundError is not None:
        missing_name = getattr(exc, 'name', None)
        if not isinstance(exc, _ModuleNotFoundError):
            return False
        if missing_name == 'twisted':
            return True
        if missing_name != 'twisted.internet':
            return False
        # A leftover namespace directory can import as twisted without
        # providing Twisted. If a regular package fails while importing
        # twisted.internet, Python removes twisted from sys.modules and
        # that original error must propagate.
        twisted = sys.modules.get('twisted')
        twisted_missing_file = getattr(twisted, '__file__', None) is None
        return twisted is not None and twisted_missing_file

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
        # Probe the module pytest-twisted actually imports. A leftover
        # twisted/ directory can still import as a namespace package.
        import twisted.internet  # noqa: F401
    except ImportError as exc:
        if _twisted_import_means_absent(exc):
            return False
        raise
    # A leftover twisted/ directory can import as a namespace package.
    # A regular twisted package with a broken internet module must keep
    # the later import error from pytest_twisted.
    twisted_module = sys.modules.get('twisted')
    if getattr(twisted_module, '__file__', None) is None:
        return False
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
        if isinstance(spec, _STRING_TYPES):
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
        names.extend(_invocation_plugin_names(config))
        names.extend(_legacy_registered_plugin_names(config))
        return [
            name.strip()
            for name in names
            if name and isinstance(name, _STRING_TYPES) and name.strip()
        ]

    def _invocation_plugin_names(config):
        names = []
        invocation = getattr(config, 'invocation_params', None)
        plugins = getattr(invocation, 'plugins', None) or []
        for plugin in plugins:
            if isinstance(plugin, _STRING_TYPES):
                names.append(plugin)
                continue
            plugin_name = getattr(plugin, '__name__', None)
            if plugin_name:
                names.append(plugin_name)
        return names

    def _legacy_registered_plugin_names(config):
        """Detect explicit module loads when invocation_params is missing."""
        if getattr(config, 'invocation_params', None) is not None:
            return []
        manager = getattr(config, 'pluginmanager', None)
        if manager is None:
            return []
        names = []
        for name in ('pytest_twisted', 'pytest_twisted_plugin'):
            if _plugin_by_name(manager, name) is not None:
                names.append(name)
        return names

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

    def _plugin_by_name(manager, name):
        getter = getattr(manager, 'get_plugin', None)
        if getter is None:
            getter = getattr(manager, 'getplugin', None)
        if getter is None:
            return None
        return getter(name)

    def _report_notice(config, message):
        """Show the notice when a warning filter turns it into an error."""
        reporter = _plugin_by_name(
            config.pluginmanager,
            'terminalreporter',
        )
        if reporter is not None:
            reporter.write_line(message)
            return
        # pytest_configure can run before the terminal reporter exists, and an
        # error warning filter means pytest will not print the warning itself.
        for stream in (sys.__stderr__, sys.stderr):
            if stream is None:
                continue
            write = getattr(stream, 'write', None)
            if write is None:
                continue
            try:
                write(message + "\n")
                flush = getattr(stream, 'flush', None)
                if flush is not None:
                    flush()
                return
            except Exception:
                continue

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

    _collected_python_files = []

    def _collector_filesystem_path(collector):
        path = getattr(collector, 'path', None)
        if path is None:
            path = getattr(collector, 'fspath', None)
        if path is None:
            return None
        return str(path)

    def _normalized_python_file(path):
        if not path:
            return None
        if path.endswith('.pyc') or path.endswith('.pyo'):
            path = path[:-1]
        if not path.endswith('.py'):
            return None
        return os.path.normcase(os.path.realpath(path))

    def _module_mapping(module):
        """Read a module dict without executing a lazy loader."""
        try:
            mapping = object.__getattribute__(module, '__dict__')
        except Exception:
            return None
        if isinstance(mapping, dict):
            return mapping
        return None

    def _module_python_file(module):
        mapping = _module_mapping(module)
        if mapping is None:
            return None
        return _normalized_python_file(mapping.get('__file__'))

    def _loaded_module_requests_twisted(module):
        mapping = _module_mapping(module)
        if mapping is None:
            return False
        declared = _names_from_plugin_spec(mapping.get('pytest_plugins'))
        for name in declared:
            if name in _REQUESTED_PLUGIN_NAMES:
                return True
        return False

    def pytest_sessionstart(session):
        """Forget collectors from an earlier pytest.main() call."""
        del _collected_python_files[:]

    def pytest_collectstart(collector):
        """Record Python files collected in this session without importing."""
        path = _normalized_python_file(_collector_filesystem_path(collector))
        if path is not None:
            _collected_python_files.append(path)

    def _registered_plugin_name(manager, plugin):
        if manager is None:
            return None
        get_name = getattr(manager, 'get_name', None)
        if get_name is not None:
            return get_name(plugin)
        list_name_plugin = getattr(manager, 'list_name_plugin', None)
        if list_name_plugin is not None:
            for name, registered in list_name_plugin():
                if registered is plugin:
                    return name
        name_map = getattr(manager, '_name2plugin', None)
        if isinstance(name_map, dict):
            for name, registered in name_map.items():
                if registered is plugin:
                    return name
        return None

    def pytest_plugin_registered(plugin, manager):
        """Fail when a conftest pytest_plugins entry requests Twisted."""
        plugin_name = _registered_plugin_name(manager, plugin)
        if plugin_name in ('pytest_twisted', 'pytest_twisted_plugin'):
            raise pytest.UsageError(_REQUIRES_TWISTED)
        if _pytest_plugins_request_twisted(plugin):
            raise pytest.UsageError(_REQUIRES_TWISTED)

    def pytest_collection_modifyitems(session, config, items):
        """Fail when a collected test module requests Twisted."""
        seen = set()
        collected = set(_collected_python_files)
        for item in items:
            module = getattr(item, 'module', None)
            if module is None or id(module) in seen:
                continue
            seen.add(id(module))
            if _pytest_plugins_request_twisted(module):
                raise pytest.UsageError(_REQUIRES_TWISTED)
        for module in list(sys.modules.values()):
            if module is None or id(module) in seen:
                continue
            module_file = _module_python_file(module)
            if module_file is None or module_file not in collected:
                continue
            seen.add(id(module))
            if _loaded_module_requests_twisted(module):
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
        del _collected_python_files[:]
        if _explicit_twisted_request(config):
            raise pytest.UsageError(_REQUIRES_TWISTED)
        _emit_inactive_notice(config)
