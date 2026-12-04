"""Minimal CLI welcome banner, adapted from vk-agent-proto/agents/ui.py."""

from __future__ import annotations

import os
import sys


VK_LOGO = "\n".join(
    line.rstrip()
    for line in r"""
██         ██    ██       ██
██        ██    ██     ██
██      ██     ██   ██
██     ██     █████
██   ██      ██   ██
██ ██       ██     ██
████       ██       ██
""".strip("\n").splitlines()
)


def print_welcome() -> None:
    """Print the slanted VK logo and italic title when the terminal supports ANSI."""
    use_color = (
        sys.stdout.isatty()
        and "NO_COLOR" not in os.environ
        and os.environ.get("TERM") != "dumb"
    )
    if use_color:
        print(f"\n\033[1;38;2;209;154;102m{VK_LOGO}\033[0m")
        print("\033[1;3;38;2;246;193;119mvk-agent\033[0m\n")
    else:
        print(f"\n{VK_LOGO}\nvk-agent\n")
