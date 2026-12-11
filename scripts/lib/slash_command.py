"""What a slash line did after it was submitted."""
import sys


def truncated(shown, original):
    shown = shown.strip()
    original = original.strip()
    for mark in ("…", "..."):
        if not shown.endswith(mark):
            continue
        head = shown[:-len(mark)].rstrip()
        if len(head) >= 4 and original.startswith(head):
            return True
    return False


def outcome(state, draft, message, screen):
    # A normal sentence never takes this path. A slash line is a command only
    # when the terminal says so.
    if not message.startswith("/"):
        return ""
    token = message.split()[0].lower()
    same = draft == message or truncated(draft, message)
    # The refusal names the command. An older refusal for a different command
    # stays on screen and must not reject the line we just submitted.
    refused = "unrecognized command" in screen.lower() and token in screen.lower()
    if refused and (same or not draft.strip()):
        return "rejected"
    if state in ("MENU", "DIALOG"):
        return "menu"
    # A picker replaces the command with its own list. The line is no longer ours.
    if draft and not same:
        return "menu"
    return ""


if __name__ == "__main__":
    print(outcome(sys.argv[1], sys.argv[2], sys.argv[3], sys.stdin.read()))
