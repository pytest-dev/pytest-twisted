"""Loading pytest-twisted must not abort pytest when Twisted is missing.

The pytest11 entry point is discovered for every pytest session. Those
sessions include projects that do not use Twisted.
"""

import os
import re
import subprocess
import sys
import textwrap

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO_ROOT, 'src')
_TIMEOUT_SECONDS = 60
_NOTICE = "Twisted is not installed"
_REQUIRES_TWISTED = "requires Twisted"


def _twisted_imports():
    try:
        import twisted  # noqa: F401
    except ImportError:
        return False
    return True


def _find_spec_available():
    try:
        import importlib.util as importlib_util  # isort: skip
    except ImportError:
        return False
    return hasattr(importlib_util, "find_spec")


def _imp_find_module_available():
    if _find_spec_available():
        import importlib.util as importlib_util  # isort: skip

        return importlib_util.find_spec("imp") is not None
    return sys.version_info[0] == 2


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

        # Python 2.7 has no importlib.util.find_spec, so the plugin probes
        # with imp.find_module. That call ignores sys.meta_path and still
        # finds an installed Twisted unless it is patched here.
        try:
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                import imp
        except ImportError:
            imp = None

        if imp is not None and hasattr(imp, "find_module"):
            _original_imp_find_module = imp.find_module

            def _imp_find_module(name, path=None):
                if _is_twisted_name(name):
                    raise ImportError("No module named {0}".format(name))
                if path is None:
                    return _original_imp_find_module(name)
                return _original_imp_find_module(name, path)

            imp.find_module = _imp_find_module

        class _MissingTwistedFinder(object):
            def find_spec(self, fullname, path=None, target=None):
                if _is_twisted_name(fullname):
                    raise ImportError("No module named {0}".format(fullname))
                return None

            def find_module(self, fullname, path=None):
                if _is_twisted_name(fullname):
                    return self
                return None

            def load_module(self, fullname):
                raise ImportError("No module named {0}".format(fullname))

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


def _run(args, cwd, env):
    command = [sys.executable, "-m", "pytest"] + _disable_other_plugin_args()
    command.extend(list(args))
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    communicate_kwargs = {}
    if sys.version_info >= (3, 3):
        communicate_kwargs['timeout'] = _TIMEOUT_SECONDS
    try:
        stdout, stderr = proc.communicate(**communicate_kwargs)
    except Exception as exc:
        timeout_expired = getattr(subprocess, 'TimeoutExpired', ())
        if timeout_expired and isinstance(exc, timeout_expired):
            proc.kill()
            stdout, stderr = proc.communicate()
        else:
            raise
    return proc.returncode, stdout or "", stderr or ""


def _run_python(args, cwd, env):
    command = [sys.executable] + list(args)
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    communicate_kwargs = {}
    if sys.version_info >= (3, 3):
        communicate_kwargs['timeout'] = _TIMEOUT_SECONDS
    try:
        stdout, stderr = proc.communicate(**communicate_kwargs)
    except Exception as exc:
        timeout_expired = getattr(subprocess, 'TimeoutExpired', ())
        if timeout_expired and isinstance(exc, timeout_expired):
            proc.kill()
            stdout, stderr = proc.communicate()
        else:
            raise
    return proc.returncode, stdout or "", stderr or ""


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
    assert _REQUIRES_TWISTED in combined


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
    assert _REQUIRES_TWISTED in combined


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

        def test_succeed():
            deferred = defer.Deferred()
            reactor.callLater(0.01, deferred.callback, 1)
            return deferred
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
    not _imp_find_module_available(),
    reason="imp.find_module is unavailable",
)
def test_blocker_reports_twisted_absence_during_imp_find_module(tmpdir):
    blocker = _blocker(tmpdir)
    script = tmpdir.join("check_imp_find_module.py")
    _write(
        script,
        """
        import imp

        try:
            imp.find_module("twisted")
        except ImportError:
            print("absent")
        else:
            raise SystemExit("imp.find_module found Twisted")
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


@pytest.mark.skipif(
    not _find_spec_available(),
    reason="importlib.util.find_spec is unavailable",
)
def test_blocker_reports_twisted_absence_during_find_spec(tmpdir):
    blocker = _blocker(tmpdir)
    script = tmpdir.join("check_find_spec.py")
    _write(
        script,
        """
        import importlib.util

        try:
            spec = importlib.util.find_spec("twisted")
        except ImportError:
            print("absent")
        else:
            if spec is None:
                print("absent")
            else:
                raise SystemExit(
                    "find_spec advertised Twisted: {0}".format(spec)
                )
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
    assert _REQUIRES_TWISTED in stdout
