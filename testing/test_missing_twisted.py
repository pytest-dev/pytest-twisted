"""Loading pytest-twisted must not abort pytest when Twisted is missing.

The pytest11 entry point imports this package for every pytest session.
Those sessions include projects that do not use Twisted.
"""

import os
import subprocess
import sys
import textwrap

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO_ROOT, 'src')
_TIMEOUT_SECONDS = 60
_SKIPPED_PLUGIN = "Twisted is not installed, so pytest-twisted is skipped"


def _twisted_imports():
    try:
        import twisted  # noqa: F401
    except ImportError:
        return False
    return True


def _write(path, content):
    path.write(textwrap.dedent(content).lstrip())


def _blocker(tmpdir):
    """Make ``import twisted`` raise, even when Twisted is installed."""
    blocker = tmpdir.mkdir("blocker")
    # None in sys.modules raises ImportError on import. CI installs Twisted,
    # and this still exercises the missing-import path there.
    _write(
        blocker.join("sitecustomize.py"),
        """
        import sys
        sys.modules["twisted"] = None
        """,
    )
    return blocker


def _child_env(blocker=None):
    parts = []
    if blocker is not None:
        parts.append(str(blocker))
    parts.append(_SRC)
    current = os.environ.get('PYTHONPATH')
    if current:
        parts.append(current)
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join(parts)
    env['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = "1"
    env.pop('PYTEST_ADDOPTS', None)
    return env


def _run(args, cwd, env):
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


def test_import_pytest_twisted_without_twisted(tmpdir):
    blocker = _blocker(tmpdir)
    script = tmpdir.join("check_import.py")
    _write(
        script,
        """
        import pytest_twisted

        print("imported-ok")

        try:
            pytest_twisted.blockon(None)
        except ImportError as exc:
            print("blockon-import-error")
            print(exc)
        else:
            raise SystemExit("blockon did not fail")

        try:
            pytest_twisted.inlineCallbacks(lambda: None)
        except ImportError as exc:
            print("decorator-import-error")
            print(exc)
        else:
            raise SystemExit("inlineCallbacks did not fail")
        """,
    )
    code, stdout, stderr = _run(
        [str(script)],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _output(stdout, stderr)
    assert code == 0, combined
    assert "imported-ok" in stdout
    assert "blockon-import-error" in stdout
    assert "decorator-import-error" in stdout
    assert _SKIPPED_PLUGIN in stdout


def test_collect_only_runs_when_twisted_is_missing(tmpdir):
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
        [
            "-m",
            "pytest",
            "-p",
            "pytest_twisted",
            "-q",
            "--collect-only",
            "test_unrelated.py",
        ],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "test_unrelated" in combined
    assert _SKIPPED_PLUGIN in combined


def test_empty_collect_only_is_not_an_internal_error(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    code, stdout, stderr = _run(
        [
            "-m",
            "pytest",
            "-p",
            "pytest_twisted",
            "-q",
            "--collect-only",
        ],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 5, combined
    assert _SKIPPED_PLUGIN in combined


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
        ["-m", "pytest", "-p", "pytest_twisted", "-q", "test_unrelated.py"],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _SKIPPED_PLUGIN in combined


def test_unrelated_test_passes_when_skip_warning_is_an_error(tmpdir):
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
        [
            "-m",
            "pytest",
            "-p",
            "pytest_twisted",
            "-q",
            "-W",
            "error",
            "test_unrelated.py",
        ],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _SKIPPED_PLUGIN in combined


@pytest.mark.skipif(
    sys.version_info < (3, 5),
    reason="async syntax is not supported on this Python",
)
def test_twisted_tests_skip_when_twisted_is_missing(tmpdir):
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_needs_twisted.py"),
        """
        import pytest_twisted

        @pytest_twisted.ensureDeferred
        async def test_needs_reactor():
            raise AssertionError("twisted test should have been skipped")

        @pytest_twisted.async_fixture()
        async def needs_reactor_fixture():
            raise AssertionError("fixture should have been skipped")

        def test_needs_fixture(needs_reactor_fixture):
            raise AssertionError("fixture should have been skipped")

        def test_unrelated(request):
            assert "twisted_greenlet" not in request.fixturenames
        """,
    )
    code, stdout, stderr = _run(
        [
            "-m",
            "pytest",
            "-p",
            "pytest_twisted",
            "-q",
            "test_needs_twisted.py",
        ],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert "2 skipped" in combined
    assert _SKIPPED_PLUGIN in combined


def test_inlinecallbacks_does_not_abort_other_modules(tmpdir):
    # Pytest stops the session on a collection error unless asked to continue.
    # The decorator raises ImportError while that module is imported. With
    # continuation, that is a normal collection error and other modules run.
    blocker = _blocker(tmpdir)
    _write(tmpdir.join("pytest.ini"), "[pytest]\n")
    _write(
        tmpdir.join("test_unrelated.py"),
        """
        def test_unrelated():
            assert True
        """,
    )
    _write(
        tmpdir.join("test_inline.py"),
        """
        import pytest_twisted

        @pytest_twisted.inlineCallbacks
        def test_needs_twisted():
            yield None
        """,
    )
    code, stdout, stderr = _run(
        [
            "-m",
            "pytest",
            "-p",
            "pytest_twisted",
            "-q",
            "--continue-on-collection-errors",
        ],
        cwd=str(tmpdir),
        env=_child_env(blocker),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 1, combined
    assert "1 passed" in combined
    assert _SKIPPED_PLUGIN in combined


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
        ["-m", "pytest", "-p", "pytest_twisted", "-q", "test_deferred.py"],
        cwd=str(tmpdir),
        env=_child_env(),
    )
    combined = _assert_plugin_did_not_abort(stdout, stderr)
    assert code == 0, combined
    assert "1 passed" in combined
    assert _SKIPPED_PLUGIN not in combined
