"""Codex launch overrides shared by member creation and session continuations."""

import re

_PLUGIN_COMPONENT = r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"
PLUGIN_ENABLED = re.compile(rf"plugins\.{_PLUGIN_COMPONENT}@{_PLUGIN_COMPONENT}\.enabled=(?:true|false)")
COMPUTER_USE_MCP_DISABLED = "mcp_servers.computer-use.enabled=false"
DISABLED_DESKTOP_TOOLS = (
    "-c", "plugins.computer-use@openai-bundled.enabled=false",
    "-c", "plugins.unified-computer-use@openai-bundled.enabled=false",
    "-c", "plugins.browser@openai-bundled.enabled=false",
    "-c", COMPUTER_USE_MCP_DISABLED,
)
