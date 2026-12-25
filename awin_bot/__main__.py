from __future__ import annotations

import logging
import os
import sys

import discord

from .bot import AwinBot
from .config import Config


def main() -> int:
    discord.utils.setup_logging(level=logging.INFO)
    try:
        config = Config.from_env(os.environ)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1
    try:
        AwinBot(config).run(config.discord_token, log_handler=None)
    except discord.LoginFailure:
        print("Discord rejected the DISCORD_TOKEN.", file=sys.stderr)
        return 1
    except discord.Forbidden:
        # Registering the command is the first step that needs access to the server.
        print("The bot is not on the Discord server DISCORD_GUILD_ID.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
