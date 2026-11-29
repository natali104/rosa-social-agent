"""Command-line interface.

    python -m rosa_agent                                  # interactive chat (Instagram comment)
    python -m rosa_agent --channel facebook_dm            # interactive chat as a private message
    python -m rosa_agent --channel team                   # marketing team: post drafts
    python -m rosa_agent --message "Колко струва кремът?" # one message, print reply and exit
"""

from __future__ import annotations

import argparse
import json
import sys

from .agent import CHANNELS, RosaAgent
from .config import MISSING_KEY_HELP, has_api_credentials


def _print_result(result, verbose: bool) -> None:
    print("\n" + result.reply + "\n")
    meta = result.summary()
    line = f"[tools: {', '.join(meta['tools']) or '-'}"
    if meta["escalations"]:
        line += f" | ESCALATED: {', '.join(meta['escalations'])}"
    if meta["flags"]:
        line += f" | flagged: {', '.join(meta['flags'])}"
    if meta["drafts"]:
        line += f" | drafts: {', '.join(meta['drafts'])}"
    if meta["guardrail_events"]:
        line += f" | guardrails: {', '.join(meta['guardrail_events'])}"
    line += f" | cost ${meta['cost_usd']:.4f}]"
    print(line)
    if verbose:
        print(json.dumps(meta, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rosa social-media AI agent (university prototype)")
    parser.add_argument("--channel", choices=CHANNELS, default="instagram_comment")
    parser.add_argument("--author", default="@customer")
    parser.add_argument("--message", help="Process a single message and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    if not has_api_credentials():
        print(MISSING_KEY_HELP, file=sys.stderr)
        return 2
    agent = RosaAgent()
    if args.message:
        _print_result(agent.handle(args.message, channel=args.channel, author=args.author), args.verbose)
        return 0

    print(f"Rosa agent - channel: {args.channel}. Type a message (empty line or Ctrl+C to exit).")
    # Comments are independent; private messages and team chats keep the conversation.
    keep_history = not args.channel.endswith("comment")
    history: list[dict] = []
    conv_id = None
    try:
        while True:
            text = input("\n> ").strip()
            if not text:
                break
            result = agent.handle(text, channel=args.channel, author=args.author,
                                  conversation_id=conv_id, history=history if keep_history else None)
            if keep_history:
                history, conv_id = result.history, result.conversation_id
            _print_result(result, args.verbose)
    except (KeyboardInterrupt, EOFError):
        pass
    print("\nBye. Actions are journaled in logs/actions.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
