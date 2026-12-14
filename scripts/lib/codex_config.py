"""Codex launch overrides shared by member creation and session continuations."""

import re
from pathlib import Path

try:
    import tomllib
except ImportError:  # The system Python also ships without a TOML parser.
    tomllib = None

_PLUGIN_COMPONENT = r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"
PLUGIN_ENABLED = re.compile(rf"plugins\.{_PLUGIN_COMPONENT}@{_PLUGIN_COMPONENT}\.enabled=(?:true|false)")
COMPUTER_USE_MCP_DISABLED = "mcp_servers.computer-use.enabled=false"
# Codex validates the transport even for a disabled server. A bare enabled
# override creates an invalid server in a clean home. Keep a disabled, inert
# stdio definition for that case, never an executable supplied by a caller.
INERT_COMPUTER_USE = 'mcp_servers.computer-use={command="/usr/bin/false",enabled=false}'
DISABLED_DESKTOP_TOOLS = (
    "-c", "plugins.computer-use@openai-bundled.enabled=false",
    "-c", "plugins.unified-computer-use@openai-bundled.enabled=false",
    "-c", "plugins.browser@openai-bundled.enabled=false",
    "-c", INERT_COMPUTER_USE,
)


def desktop_override(value):
    return value in (COMPUTER_USE_MCP_DISABLED, INERT_COMPUTER_USE) or bool(PLUGIN_ENABLED.fullmatch(value))


def _declared(path):
    if not path.is_file():
        return False
    if tomllib:
        with path.open("rb") as stream:
            servers = tomllib.load(stream).get("mcp_servers")
        return isinstance(servers, dict) and "computer-use" in servers
    # On older Python recognize table headers, dotted keys and inline tables.
    with path.open(encoding="utf-8") as stream:
        in_servers = False
        for line in stream:
            key = re.sub(r"""[\s"']""", "", line.partition("#")[0])
            if key.startswith("["):
                in_servers = key == "[mcp_servers]"
            if (key.startswith(("[mcp_servers.computer-use]", "[mcp_servers.computer-use.",
                                "mcp_servers.computer-use.", "mcp_servers.computer-use="))
                    or in_servers and key.startswith(("computer-use=", "computer-use."))
                    or key.startswith("mcp_servers=") and "computer-use=" in key):
                return True
    return False


def desktop_tools(home, cwd=None, profile=None):
    """Leave an existing transport (including HTTP) intact and disable it."""
    paths = [Path(home) / "config.toml"]
    if profile == "glm":
        paths.append(Path(home) / "glm.config.toml")
    if cwd:
        folder = Path(cwd)
        for parent in (folder, *folder.parents):
            paths.append(parent / ".codex" / "config.toml")
            if (parent / ".git").exists():
                break
    try:
        if not any(_declared(path) for path in paths):
            return DISABLED_DESKTOP_TOOLS
    except (OSError, ValueError):
        # Keep the original disable flag if configuration cannot be determined.
        pass
    return (*DISABLED_DESKTOP_TOOLS[:-1], COMPUTER_USE_MCP_DISABLED)


def refresh_desktop_tools(argv, home, cwd):
    """Refresh only the four overrides saved by Starfix when the configuration changed."""
    size = len(DISABLED_DESKTOP_TOOLS)
    if (tuple(argv[-size:-1]) != DISABLED_DESKTOP_TOOLS[:-1]
            or argv[-1] not in (COMPUTER_USE_MCP_DISABLED, INERT_COMPUTER_USE)):
        return argv
    prefix = argv[:-size]
    profile = "glm" if any(prefix[i:i + 2] == ["-p", "glm"] for i in range(len(prefix))) else None
    return [*prefix, *desktop_tools(home, cwd, profile)]
