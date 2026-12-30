import sys

import pytest


_INACTIVE_WARNING = "Twisted is not installed, so pytest-twisted is inactive"
_INSTALL_MESSAGE = "Install Twisted to use pytest-twisted."


@pytest.fixture(autouse=True)
def _child_pytest_environment(testdir, request, monkeypatch):
    # Exercise the installed entry point without loading unrelated plugins.
    manager = request.config.pluginmanager
    disabled = []
    for plugin, _dist in manager.list_plugin_distinfo():
        name = manager.get_name(plugin)
        if name and name != "twisted":
            disabled.append("-p no:" + name)
    monkeypatch.setenv("PYTEST_ADDOPTS", " ".join(disabled))
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    testdir.makepyfile(test_plain="def test_plain(): pass")


@pytest.fixture
def missing_twisted(testdir):
    # Block the import in the child while leaving Twisted installed in tox.
    testdir.makepyfile(sitecustomize="""
        import sys

        if sys.version_info[0] == 2:
            import __builtin__ as builtins
            import pkgutil

            find_loader = pkgutil.find_loader

            def hide_loader(name):
                if name != "twisted":
                    return find_loader(name)

            pkgutil.find_loader = hide_loader

            def missing():
                return ImportError("No module named twisted")
        else:
            import builtins

            def missing():
                return ModuleNotFoundError(
                    "No module named twisted", name="twisted"
                )

        original_import = builtins.__import__

        def hide_twisted(name, *args, **kwargs):
            if name == "twisted" or name.startswith("twisted."):
                raise missing()
            return original_import(name, *args, **kwargs)

        builtins.__import__ = hide_twisted
    """)


@pytest.mark.parametrize("warning_action", ["default", "ignore", "error"])
def test_unrelated_suite_runs_without_twisted(
    testdir, missing_twisted, warning_action,
):
    result = testdir.runpytest_subprocess("-q", "-W", warning_action)

    assert result.ret == 0
    result.stdout.fnmatch_lines(["*1 passed*"])
    output = result.stdout.str() + result.stderr.str()
    assert (_INACTIVE_WARNING in output) == (warning_action != "ignore")


@pytest.mark.parametrize(
    "option",
    [("-p", "twisted"), ("--reactor", "default")],
)
def test_explicit_cli_request_requires_twisted(
    testdir, missing_twisted, option,
):
    result = testdir.runpytest_subprocess("-W", "ignore", *option)

    assert result.ret == 4
    result.stderr.fnmatch_lines(["*" + _INSTALL_MESSAGE + "*"])


@pytest.mark.parametrize("declaration", ["twisted", ["twisted"]])
def test_root_conftest_request_requires_twisted(
    testdir, missing_twisted, declaration,
):
    testdir.makeconftest("pytest_plugins = {!r}".format(declaration))

    result = testdir.runpytest_subprocess("-W", "ignore")

    assert result.ret == 4
    result.stderr.fnmatch_lines(["*" + _INSTALL_MESSAGE + "*"])


def test_unhashable_plugin_does_not_abort_pytest(testdir, missing_twisted):
    script = testdir.makepyfile(runner="""
        import sys

        import pytest

        class UnhashablePlugin(object):
            __hash__ = None

        args = ["-q"] + sys.argv[1:]
        raise SystemExit(pytest.main(args, plugins=[UnhashablePlugin()]))
    """)

    result = testdir.run(sys.executable, str(script), timeout=30)
    if result.ret != 0:
        baseline = testdir.run(
            sys.executable, str(script), "-p", "no:twisted", timeout=30,
        )
        if "unhashable type: 'UnhashablePlugin'" in baseline.stderr.str():
            pytest.skip("this pytest cannot run with an unhashable plugin")

    assert result.ret == 0
    result.stdout.fnmatch_lines(
        ["*" + _INACTIVE_WARNING + "*", "*1 passed*"],
    )


def test_broken_twisted_import_surfaces(testdir):
    testdir.makepyfile(twisted='raise ImportError("Twisted failed to load")')

    result = testdir.runpytest_subprocess("-q")

    assert result.ret != 0
    result.stderr.fnmatch_lines(["*ImportError:*Twisted failed to load*"])
    assert _INACTIVE_WARNING not in result.stdout.str()
