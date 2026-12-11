"""Remove the calling agent's environment before starting a server or member."""
import os
import sys


def clean_environment():
    prefixes = ("ANTHROPIC_", "CLAUDE_", "CLAUDECODE", "CODEX_", "OPENAI_")
    exact = {"CC_SEAT", "ITERM_SESSION_ID", "TERM_SESSION_ID"}
    return {key: value for key, value in os.environ.items()
            if key not in exact and not key.startswith(prefixes)}


if __name__ == "__main__":
    os.execvpe(sys.argv[1], sys.argv[1:], clean_environment())
