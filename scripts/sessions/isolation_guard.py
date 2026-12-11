"""Guardrails preventing isolated test instances from touching real desktop apps."""

import os

TRUTHY = frozenset({"1", "true", "yes", "on"})


class DesktopIsolationError(RuntimeError):
    """Raised when a test-isolated Starfix instance tries to automate a real desktop app."""


def is_test_isolated(env=None):
    source = os.environ if env is None else env
    try:
        import sys
        from pathlib import Path

        scripts = Path(__file__).resolve().parents[1]
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        from lib import isolation_guard as lib_guard  # noqa: WPS433

        if lib_guard.is_test_instance(source):
            return True
    except Exception:
        pass
    for key in ("FLEET_TEST_ISOLATED", "STARFIX_TEST_ISOLATED"):
        val = source.get(key)
        if isinstance(val, str) and val.strip().lower() in TRUTHY:
            return True
    kind = source.get("FLEET_INSTANCE_KIND")
    if isinstance(kind, str) and kind.strip().lower() == "test":
        return True
    if source.get("PYTEST_CURRENT_TEST"):
        return True
    return False


def check_desktop(app_name="Gemini", *, env=None):
    """Block desktop automation when running inside a test-isolated instance."""
    if is_test_isolated(env=env):
        raise DesktopIsolationError(f"测试实例禁止操作真实 {app_name} 桌面版")
    return True
