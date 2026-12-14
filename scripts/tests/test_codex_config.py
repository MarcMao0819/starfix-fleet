import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib import codex_config  # noqa: E402

DECLARED = (
    '[mcp_servers.computer-use]\ncommand = "fixture"\n',
    '[mcp_servers."computer-use"]\nurl = "fixture"\n',
    '[mcp_servers.computer-use.env]\nDISPLAY = ":0"\n',
    '[ mcp_servers . "computer-use" . tools . click ]\nenabled = true\n',
    '[mcp_servers]\ncomputer-use = { command = "fixture" }\n',
    '[mcp_servers]\ncomputer-use.command = "fixture"\n',
    'mcp_servers.computer-use.command = "fixture"\n',
    'mcp_servers = { computer-use = { command = "fixture" } }\n',
)
NOT_DECLARED = (
    '[plugins."computer-use@openai-bundled"]\nenabled = true\n',
    '[mcp_servers.computer-user]\ncommand = "fixture"\n',
    '[mcp_servers.other]\ncommand = "fixture"\n',
    '# [mcp_servers.computer-use.env]\n',
)


class DeclaredTests(unittest.TestCase):
    def check(self, text, expected):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(text)
            if codex_config.tomllib:
                self.assertEqual(codex_config._declared(path), expected, text)
            with patch.object(codex_config, "tomllib", None):
                self.assertEqual(codex_config._declared(path), expected, text)

    def test_declared_servers_match_with_and_without_tomllib(self):
        for text in DECLARED:
            with self.subTest(text=text):
                self.check(text, True)

    def test_undeclared_servers_match_with_and_without_tomllib(self):
        for text in NOT_DECLARED:
            with self.subTest(text=text):
                self.check(text, False)

    def test_subtable_only_keeps_the_existing_transport_without_tomllib(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.toml").write_text('[mcp_servers.computer-use.env]\nDISPLAY = ":0"\n')
            with patch.object(codex_config, "tomllib", None):
                options = codex_config.desktop_tools(folder)
        self.assertEqual(options[-1], codex_config.COMPUTER_USE_MCP_DISABLED)


if __name__ == "__main__":
    unittest.main()
