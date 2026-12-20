"""Loading pytest-twisted must not abort pytest when Twisted is missing.

The pytest11 entry point is discovered for every pytest session. Those
sessions include projects that do not use Twisted.
"""

import glob
import os
import re
import subprocess
import sys
import textwrap

import pytest

try:
    import venv
except ImportError:
    venv = None

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO_ROOT, 'src')
_TIMEOUT_SECONDS = 60
_WHEEL_TIMEOUT_SECONDS = 180
_NOTICE = "Twisted is not installed"
_REQUIRES_TWISTED = "requires Twisted"
_MISSING_TWISTED = "twisted"


def _twisted_imports():
    try:
        import twisted  # noqa: F401
    except ImportError:
        return False
    return True


def _write(path, content):
    path.write(textwrap.dedent(content).lstrip())


def _plugin_module_name():
    setup_py = os.path.join(_REPO_ROOT, "setup.py")
    with open(setup_py) as setup_file:
        text = setup_file.read()
    match = re.search(r'["\']twisted\s*=\s*([^"\']+)["\']', text)
    assert match is not None, text
    return match.group(1).strip()


def _write_distinfo(tmpdir):
    """Expose the working tree plugin through a pytest11 entry point."""
    distinfo_root = tmpdir.mkdir("distinfo")
    distinfo = distinfo_root.mkdir("pytest_twisted-1.14.3.dist-info")
    _write(
        distinfo.join("METADATA"),
        """
        Metadata-Version: 2.1
        Name: pytest-twisted
        Version: 1.14.3
        """,
    )
    _write(
        distinfo.join("entry_points.txt"),
        """
        [pytest11]
        twisted = {0}
        """.format(_plugin_module_name()),
    )
    return distinfo_root


def _blocker(tmpdir):
    """Make ``import twisted`` raise, even when Twisted is installed."""
    blocker = tmpdir.mkdir("blocker")
    # A meta-path finder hides an installed Twisted without putting None in
    # sys.modules. pytest -p twisted marks the name twisted for assertion
    # rewriting before it looks up the pytest11 entry point, and None there
    # crashes pytest itself.
    _write(
        blocker.join("sitecustomize.py"),
        """
        import sys

        def _is_twisted_name(fullname):
            return fullname == "twisted" or fullname.startswith("twisted.")

        # pytest -p twisted marks the name twisted for assertion rewriting.
        # The rewrite hook asks PathFinder for that module, so hiding Twisted
        # there is what makes an installed copy look absent.
        try:
            from importlib.machinery import PathFinder
        except ImportError:
            PathFinder = None

        if PathFinder is not None:
            _original_find_spec = PathFinder.find_spec

            def _find_spec(*args, **kwargs):
                # pytest's assertion rewriter stores PathFinder.find_spec on
                # the hook class, so this can be called as a bound method.
                if args and not isinstance(args[0], str):
                    args = args[1:]
                fullname = args[0] if args else kwargs.get("fullname")
                path = args[1] if len(args) > 1 else kwargs.get("path")
                target = args[2] if len(args) > 2 else kwargs.get("target")
                if fullname is not None and _is_twisted_name(fullname):
                    return None
                return _original_find_spec(fullname, path, target)

            PathFinder.find_spec = staticmethod(_find_spec)

        # Python 2.7 reports a missing import as ImportError without a module
        # name, so the plugin falls back to pkgutil.find_loader. Hide Twisted
        # there as well or an installed copy still looks present.
        try:
            import pkgutil
        except ImportError:
            pkgutil = None

        if pkgutil is not None and hasattr(pkgutil, "find_loader"):
            _original_find_loader = pkgutil.find_loader

            def _find_loader(fullname):
                if fullname is not None and _is_twisted_name(fullname):
                    return None
                return _original_find_loader(fullname)

            pkgutil.find_loader = _find_loader

        try:
            _missing_error = ModuleNotFoundError
        except NameError:
            _missing_error = ImportError

        def _missing_twisted_error(fullname):
            error = _missing_error("No module named {0}".format(fullname))
            try:
                error.name = "twisted"
            except Exception:
                pass
            return error

        class _MissingTwistedFinder(object):
            def find_spec(self, fullname, path=None, target=None):
                if _is_twisted_name(fullname):
                    raise _missing_twisted_error(fullname)
                return None

            def find_module(self, fullname, path=None):
                if _is_twisted_name(fullname):
                    return self
                return None

            def load_module(self, fullname):
                raise _missing_twisted_error(fullname)

        sys.meta_path.insert(0, _MissingTwistedFinder())
        """,
    )
    return blocker


def _broken_twisted(tmpdir):
    """Install a Twisted package that raises ImportError during import."""
    root = tmpdir.mkdir("broken_twisted")
    package = root.mkdir("twisted")
    _write(
        package.join("__init__.py"),
        """
        raise ImportError(
            "twisted failed to initialize: missing zope.interface"
        )
        """,
    )
    return root


def _pytest11_plugin_names():
    names = set()
    try:
        from importlib.metadata import distributions
    except ImportError:
        distributions = None

    if distributions is not None:
        for dist in distributions():
            entry_points = dist.entry_points
            if hasattr(entry_points, 'select'):
                selected = entry_points.select(group='pytest11')
            elif isinstance(entry_points, dict):
                selected = entry_points.get('pytest11', [])
            else:
                selected = [
                    ep
                    for ep in entry_points
                    if getattr(ep, 'group', None) == 'pytest11'
                ]
            for ep in selected:
                names.add(ep.name)
        return names

    import pkg_resources

    for ep in pkg_resources.iter_entry_points('pytest11'):
        names.add(ep.name)
    return names


def _disable_other_plugin_args():
    args = []
    for name in sorted(_pytest11_plugin_names()):
        if name != "twisted":
            args.extend(["-p", "no:{0}".format(name)])
    return args


def _child_env(tmpdir, blocker=None, extra_path=None):
    parts = []
    if blocker is not None:
        parts.append(str(blocker))
    if extra_path is not None:
        parts.append(str(extra_path))
    parts.append(str(_write_distinfo(tmpdir)))
    parts.append(_SRC)
    current = os.environ.get('PYTHONPATH')
    if current:
        parts.append(current)
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join(parts)
    env.pop('PYTEST_DISABLE_PLUGIN_AUTOLOAD', None)
    env.pop('PYTEST_ADDOPTS', None)
    env.pop('PYTEST_PLUGINS', None)
    return env


def _communicate(proc, timeout):
    communicate_kwargs = {}
    if sys.version_info >= (3, 3):
        communicate_kwargs['timeout'] = timeout
    try:
        stdout, stderr = proc.communicate(**communicate_kwargs)
    except Exception as exc:
        timeout_expired = getattr(subprocess, 'TimeoutExpired', ())
        if timeout_expired and isinstance(exc, timeout_expired):
            proc.kill()
            stdout, stderr = proc.communicate()
            raise AssertionError(
                "child process timed out after {0} seconds\n{1}".format(
                    timeout,
                    _output(stdout or "", stderr or ""),
                )
            )
        raise
    return proc.returncode, stdout or "", stderr or ""


def _run_command(command, cwd, env, timeout):
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    return _communicate(proc, timeout)


def _run(args, cwd, env):
    command = [sys.executable, "-m", "pytest"] + _disable_other_plugin_args()
    command.extend(list(args))
    return _run_command(command, cwd, env, _TIMEOUT_SECONDS)


def _run_python(args, cwd, env):
    command = [sys.executable] + list(args)
    return _run_command(command, cwd, env, _TIMEOUT_SECONDS)


def _output(stdout, stderr):
    return "---- stdout\n{0}\n---- stderr\n{1}".format(stdout, stderr)


def _assert_plugin_did_not_abort(stdout, stderr):
    combined = _output(stdout, stderr)
    assert "Error while loading plugin" not in combined, combined
    assert "INTERNALERROR" not in combined, combined
    return combined


def test_plain_collect_only_runs_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "--collect-only", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "test_unrelated" in combined
    assert _NOTICE in combined


def test_empty_collect_only_is_not_an_internal_error(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    code, stdout, stderr = _run(
        ["-q", "--collect-only"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 5, combined
    assert _NOTICE in combined


def test_empty_collect_only_notice_visible_when_warnings_error(tmpdir):
    blocker = _blocker(tmpdir)
    _write(
        tmpdir.join("pytest.ini"),
        """
        [pytest]
        filterwarnings = error
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "--collect-only", "-W", "error"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 5, combined
    assert _NOTICE in combined


def test_unrelated_test_passes_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated(request):
            assert "twisted_greenlet" not in request.fixturenames
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _NOTICE in combined


def test_missing_original_stderr_does_not_abort_when_warnings_are_errors(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    _write(
        tmpdir.join("pytest.ini"),
        """
        [pytest]
        filterwarnings = error
        """,
    )
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    script = tmpdir.join("invoke_without_original_stderr.py")
    _write(
        script,
        """
        import sys
        import pytest

        sys.__stderr__ = None
        args = ["-q", "-W", "error", "test_unrelated.py"] + {0!r}
        raise SystemExit(pytest.main(args))
        """.format(_disable_other_plugin_args()),
    )
    code, stdout, stderr = _run_python(
        [str(script)],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert "AttributeError" not in combined


def test_unrelated_test_passes_when_notice_warning_is_an_error(tmpdir):
    blocker = _blocker(tmpdir)
    _write(
        tmpdir.join("pytest.ini"),
        """
        [pytest]
        filterwarnings = error
        """,
    )
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "-W", "error", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _NOTICE in combined


def test_hooks_stay_inactive_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["--fixtures", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "twisted_greenlet" not in combined
    assert _NOTICE in combined


def test_import_twisted_is_a_collection_error_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_needs_twisted.py"),
        """
        import twisted

        def test_needs_twisted():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_needs_twisted.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 2, combined
    assert "ERROR" in combined or "error" in combined.lower()


def test_import_pytest_twisted_is_a_collection_error_when_twisted_is_missing(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_needs_plugin.py"),
        """
        import pytest_twisted

        def test_needs_plugin():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_needs_plugin.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 2, combined
    assert _MISSING_TWISTED in combined.lower()


@pytest.mark.skipif(
    sys.version_info < (3, 5),
    reason="async syntax is not supported on this Python",
)
def test_twisted_tests_fail_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_needs_twisted.py"),
        """
        import pytest_twisted

        @pytest_twisted.ensureDeferred
        async def test_needs_reactor():
            raise AssertionError("twisted test should not have been skipped")

        @pytest_twisted.async_fixture()
        async def needs_reactor_fixture():
            raise AssertionError("fixture should not have been skipped")

        def test_needs_fixture(needs_reactor_fixture):
            raise AssertionError("fixture should not have been skipped")

        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_needs_twisted.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 2, combined
    assert "skipped" not in combined
    assert _MISSING_TWISTED in combined.lower()


def test_explicit_plugin_request_fails_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-p", "twisted", "-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_pytest_plugins_declaration_fails_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("conftest.py"),
        """
        pytest_plugins = ["twisted"]
        """,
    )
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "-W", "ignore", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_test_module_pytest_plugins_declaration_fails_when_twisted_is_missing(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_plain.py"),
        """
        pytest_plugins = ["twisted"]

        def test_plain():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "-W", "ignore", "test_plain.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_unicode_pytest_plugins_declaration_fails_when_twisted_is_missing(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("conftest.py"),
        """
        pytest_plugins = u"twisted"
        """,
    )
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "-W", "ignore", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_pytest_main_plugins_request_fails_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_plain.py"),
        """
        def test_plain():
            assert True
        """,
    )
    script = tmpdir.join("invoke_pytest_main.py")
    _write(
        script,
        """
        import pytest

        args = ["-q", "-W", "ignore", "test_plain.py"] + {0!r}
        raise SystemExit(pytest.main(args, plugins=["twisted"]))
        """.format(_disable_other_plugin_args()),
    )
    code, stdout, stderr = _run_python(
        [str(script)],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


@pytest.mark.parametrize("reactor", ["default", "qt6reactor"])
def test_reactor_option_fails_when_twisted_is_missing(tmpdir, reactor):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["--reactor", reactor, "-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def _namespace_twisted(tmpdir, with_internet=False):
    """Leave a Twisted namespace directory with no package modules."""
    root = tmpdir.mkdir("namespace_twisted")
    package = root.mkdir("twisted")
    plugins = package.mkdir("plugins")
    _write(plugins.join("dropin.cache"), "leftover\n")
    if with_internet:
        internet = package.mkdir("internet")
        _write(internet.join("dropin.cache"), "leftover\n")
    blocker = tmpdir.mkdir("namespace_blocker")
    _write(
        blocker.join("sitecustomize.py"),
        """
        # Hide a real Twisted install while leaving this leftover namespace
        # directory visible. Removing site-packages would also hide pytest.
        try:
            from importlib.machinery import PathFinder
        except ImportError:
            PathFinder = None

        _LEFTOVER = {0!r}

        if PathFinder is not None:
            _original_find_spec = PathFinder.find_spec

            def _find_spec(*args, **kwargs):
                if args and not isinstance(args[0], str):
                    args = args[1:]
                fullname = args[0] if args else kwargs.get("fullname")
                path = args[1] if len(args) > 1 else kwargs.get("path")
                target = args[2] if len(args) > 2 else kwargs.get("target")
                if fullname == "twisted":
                    return _original_find_spec(fullname, [_LEFTOVER], target)
                if fullname is not None and fullname.startswith("twisted."):
                    return _original_find_spec(fullname, path, target)
                return _original_find_spec(fullname, path, target)

            PathFinder.find_spec = staticmethod(_find_spec)
        """.format(str(root)),
    )
    return root, blocker


@pytest.mark.skipif(
    sys.version_info < (3, 3),
    reason="namespace packages require Python 3.3 or later",
)
def test_leftover_twisted_namespace_does_not_abort_pytest(tmpdir):
    leftover, blocker = _namespace_twisted(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    code, stdout, stderr = _run(
        ["-q", "--collect-only"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker, extra_path=leftover),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 5, combined
    assert _NOTICE in combined


@pytest.mark.skipif(
    sys.version_info < (3, 3),
    reason="namespace packages require Python 3.3 or later",
)
def test_leftover_twisted_internet_namespace_does_not_abort_pytest(tmpdir):
    leftover, blocker = _namespace_twisted(tmpdir, with_internet=True)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    code, stdout, stderr = _run(
        ["-q", "--collect-only"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker, extra_path=leftover),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 5, combined
    assert _NOTICE in combined


@pytest.mark.skipif(
    sys.version_info < (3, 5),
    reason="importlib.util.LazyLoader requires Python 3.5 or later",
)
def test_lazy_unrelated_module_does_not_abort_collection(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("lazy_optional.py"),
        """
        raise ImportError("lazy optional dependency missing")
        """,
    )
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    script = tmpdir.join("invoke_with_lazy_module.py")
    _write(
        script,
        """
        import importlib.machinery
        import importlib.util
        import sys
        import pytest

        lazy_path = sys.argv[1]
        loader = importlib.machinery.SourceFileLoader(
            "lazy_optional",
            lazy_path,
        )
        spec = importlib.util.spec_from_loader("lazy_optional", loader)
        spec.loader = importlib.util.LazyLoader(loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules["lazy_optional"] = module
        spec.loader.exec_module(module)
        args = ["-q", "test_unrelated.py"] + {0!r}
        raise SystemExit(pytest.main(args))
        """.format(_disable_other_plugin_args()),
    )
    code, stdout, stderr = _run_python(
        [str(script), str(tmpdir.join("lazy_optional.py"))],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert "lazy optional dependency missing" not in combined
    assert _NOTICE in combined


def test_regular_twisted_with_namespace_internet_is_surfaced(tmpdir):
    root = tmpdir.mkdir("regular_twisted_namespace_internet")
    package = root.mkdir("twisted")
    internet = package.mkdir("internet")
    _write(package.join("__init__.py"), "# regular package\n")
    _write(internet.join("dropin.cache"), "leftover\n")
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, extra_path=root),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "defer" in combined or "twisted.internet" in combined
    assert _NOTICE not in combined


def test_regular_twisted_init_missing_internet_is_surfaced(tmpdir):
    root = tmpdir.mkdir("regular_twisted_init_missing_internet")
    package = root.mkdir("twisted")
    _write(package.join("__init__.py"), "import twisted.internet\n")
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, extra_path=root),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "twisted.internet" in combined
    assert _NOTICE not in combined


def test_broken_regular_twisted_missing_internet_is_surfaced(tmpdir):
    root = tmpdir.mkdir("broken_regular_twisted")
    package = root.mkdir("twisted")
    _write(package.join("__init__.py"), "# regular package without internet\n")
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, extra_path=root),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "twisted.internet" in combined
    assert _NOTICE not in combined


def _link_directory(link, target):
    try:
        os.symlink(str(target), str(link))
        return True
    except (AttributeError, NotImplementedError, OSError):
        pass
    if sys.platform != "win32":
        return False
    code = subprocess.call(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return code == 0


def test_symlinked_empty_module_pytest_plugins_fails_when_twisted_is_missing(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    real = tmpdir.mkdir("real_support")
    collected = tmpdir.join("collected_support")
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        real.join("test_support.py"),
        """
        pytest_plugins = ["twisted"]
        """,
    )
    _write(
        tmpdir.join("conftest.py"),
        """
        import test_support
        """,
    )
    _write(
        tmpdir.join("test_plain.py"),
        """
        def test_plain():
            assert True
        """,
    )
    if not _link_directory(collected, real):
        pytest.skip("directory links are unavailable")
    env = _child_env(tmpdir, blocker=blocker)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(real), env["PYTHONPATH"]],
    )
    code, stdout, stderr = _run(
        ["-q", "-W", "ignore", "collected_support", "test_plain.py"],
        cwd=str(tmpdir),
        env=env,
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_empty_test_module_pytest_plugins_fails_when_twisted_is_missing(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_support.py"),
        """
        pytest_plugins = ["twisted"]
        """,
    )
    _write(
        tmpdir.join("test_plain.py"),
        """
        def test_plain():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "-W", "ignore"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_pytest_plugins_declaration_does_not_leak_across_pytest_main_calls(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    first = tmpdir.mkdir("first_project")
    second = tmpdir.mkdir("second_project")
    _write(first.join("pytest.ini"), "[pytest]\n")
    _write(
        first.join("test_support.py"),
        """
        pytest_plugins = ["twisted"]
        """,
    )
    _write(
        first.join("test_first_plain.py"),
        """
        def test_first_plain():
            assert True
        """,
    )
    _write(second.join("pytest.ini"), "[pytest]\n")
    _write(
        second.join("test_second_plain.py"),
        """
        def test_second_plain():
            assert True
        """,
    )
    script = tmpdir.join("invoke_pytest_main_twice.py")
    _write(
        script,
        """
        import os
        import sys
        import pytest

        extra = {0!r}
        os.chdir(sys.argv[1])
        first = pytest.main(["-q", "-W", "ignore"] + extra)
        print("FIRST", first)
        os.chdir(sys.argv[2])
        second = pytest.main(["-q", "-W", "ignore"] + extra)
        print("SECOND", second)
        raise SystemExit(0 if first != 0 and second == 0 else 1)
        """.format(_disable_other_plugin_args()),
    )
    code, stdout, stderr = _run_python(
        [str(script), str(first), str(second)],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code == 0, combined
    assert "FIRST 0" not in stdout
    assert "SECOND 0" in stdout
    assert "1 passed" in combined
    assert _REQUIRES_TWISTED in combined


def test_broken_twisted_import_is_surfaced(tmpdir):
    broken = _broken_twisted(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, extra_path=broken),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "twisted failed to initialize: missing zope.interface" in combined
    assert _NOTICE not in combined


def test_disabled_plugin_gives_no_notice_for_plain_tests(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    code, stdout, stderr = _run(
        ["-p", "no:twisted", "-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _NOTICE not in combined


@pytest.mark.skipif(
    not _twisted_imports(),
    reason="Twisted is not installed",
)
def test_deferred_test_still_runs_when_twisted_is_installed(tmpdir):
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_deferred.py"),
        """
        from twisted.internet import defer, reactor

        _completed = []

        def test_succeed():
            deferred = defer.Deferred()

            def _mark_complete(result):
                _completed.append(result)
                return result

            deferred.addCallback(_mark_complete)
            reactor.callLater(0.01, deferred.callback, 1)
            return deferred

        def teardown_module(module):
            assert _completed == [1]
        """,
    )
    code, stdout, stderr = _run(
        ["-q", "test_deferred.py"],
        cwd=str(tmpdir),
        env=_child_env(tmpdir),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _NOTICE not in combined


@pytest.mark.skipif(
    not hasattr(subprocess, "TimeoutExpired"),
    reason="subprocess timeouts require Python 3.3 or later",
)
def test_child_timeout_fails_instead_of_returning_output(tmpdir):
    script = tmpdir.join("hang.py")
    _write(
        script,
        """
            import sys
            import time
            sys.stdout.write("requires Twisted")
            sys.stdout.write(chr(10))
            sys.stdout.flush()
            time.sleep(5)
        """,
    )
    try:
        _run_command(
            [sys.executable, str(script)],
            cwd=str(tmpdir),
            env=os.environ.copy(),
            timeout=1,
        )
    except AssertionError as exc:
        assert "timed out" in str(exc)
        assert "requires Twisted" in str(exc)
    else:
        raise AssertionError("timed-out child was treated as a finished run")


def test_pytest_main_module_plugin_request_fails_when_twisted_is_missing(
    tmpdir,
):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_plain.py"),
        """
        def test_plain():
            assert True
        """,
    )
    script = tmpdir.join("invoke_pytest_main_module.py")
    _write(
        script,
        """
        import pytest

        args = ["-q", "-W", "ignore", "test_plain.py"] + {0!r}
        raise SystemExit(
            pytest.main(args, plugins=["pytest_twisted_plugin"])
        )
        """.format(_disable_other_plugin_args()),
    )
    code, stdout, stderr = _run_python(
        [str(script)],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert "INTERNALERROR" not in combined, combined
    assert "1 passed" not in combined
    assert _REQUIRES_TWISTED in combined
    assert "install" in combined.lower()


def test_blocker_makes_import_twisted_look_absent(tmpdir):
    blocker = _blocker(tmpdir)
    script = tmpdir.join("check_import_twisted.py")
    _write(
        script,
        """
        try:
            import twisted
        except ImportError as exc:
            print("absent")
            print(type(exc).__name__)
            print(getattr(exc, "name", None))
            print(exc)
        else:
            raise SystemExit("import twisted succeeded")
        """,
    )
    code, stdout, stderr = _run_python(
        [str(script)],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code == 0, combined
    assert "absent" in stdout
    assert _MISSING_TWISTED in stdout.lower()


def test_direct_import_of_pytest_twisted_requires_twisted(tmpdir):
    blocker = _blocker(tmpdir)
    script = tmpdir.join("check_import.py")
    _write(
        script,
        """
        try:
            import pytest_twisted
        except ImportError as exc:
            print("import-error")
            print(exc)
        else:
            raise SystemExit("import succeeded")
        """,
    )
    code, stdout, stderr = _run_python(
        [str(script)],
        cwd=str(tmpdir),
        env=_child_env(tmpdir, blocker=blocker),
    )
    combined = _output(stdout, stderr)
    assert code == 0, combined
    assert "import-error" in stdout
    assert _MISSING_TWISTED in stdout.lower()


def _build_project_wheel(tmpdir):
    wheelhouse = tmpdir.mkdir("wheelhouse")
    command = [
        sys.executable,
        "-m",
        "pip",
        "wheel",
        "--no-deps",
        "-w",
        str(wheelhouse),
        _REPO_ROOT,
    ]
    code, stdout, stderr = _run_command(
        command,
        cwd=_REPO_ROOT,
        env=os.environ.copy(),
        timeout=_WHEEL_TIMEOUT_SECONDS,
    )
    combined = _output(stdout, stderr)
    assert code == 0, combined
    wheels = glob.glob(os.path.join(str(wheelhouse), "*.whl"))
    assert wheels, combined
    wheels.sort()
    return wheels[-1]


def _project_wheel(tmpdir):
    # Always build from the working tree so a stale dist/ wheel cannot hide a
    # missing loader module or pytest11 entry point.
    return _build_project_wheel(tmpdir)


def _venv_python(venv_dir):
    if sys.platform == "win32":
        return os.path.join(str(venv_dir), "Scripts", "python.exe")
    return os.path.join(str(venv_dir), "bin", "python")


def _clean_install_env():
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    return env


@pytest.mark.skipif(
    venv is None,
    reason="venv is required for a clean environment without Twisted",
)
def test_built_wheel_plain_collect_only_without_twisted(tmpdir):
    """Reproduce the original startup failure from an installed wheel."""
    wheel = _project_wheel(tmpdir)
    venv_dir = tmpdir.mkdir("clean_venv")
    builder = venv.EnvBuilder(with_pip=True)
    try:
        builder.create(str(venv_dir))
    except Exception as exc:
        message = str(exc).lower()
        if "ensurepip" in message or "venv" in message:
            pytest.skip(
                "clean virtualenv is unavailable: {0}".format(exc)
            )
        raise
    python = _venv_python(venv_dir)
    env = _clean_install_env()

    install = [
        python,
        "-m",
        "pip",
        "install",
        "pytest",
        wheel,
    ]
    code, stdout, stderr = _run_command(
        install,
        cwd=str(tmpdir),
        env=env,
        timeout=_WHEEL_TIMEOUT_SECONDS,
    )
    combined = _output(stdout, stderr)
    assert code == 0, combined

    probe = [
        python,
        "-c",
        "import twisted",
    ]
    code, stdout, stderr = _run_command(
        probe,
        cwd=str(tmpdir),
        env=env,
        timeout=_TIMEOUT_SECONDS,
    )
    combined = _output(stdout, stderr)
    assert code != 0, combined
    assert _MISSING_TWISTED in combined.lower()

    empty = tmpdir.mkdir("empty_project")
    command = [python, "-m", "pytest", "-q", "--collect-only"]
    code, stdout, stderr = _run_command(
        command,
        cwd=str(empty),
        env=env,
        timeout=_TIMEOUT_SECONDS,
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 5, combined
    assert _NOTICE in combined
    assert "Error while loading plugin" not in combined
