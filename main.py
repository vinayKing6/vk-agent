"""Minimal CLI entry point (one-shot and interactive REPL)."""

from __future__ import annotations

import argparse
import asyncio
import json

from llm import create_llm_from_env
from loop import Agent
from models import ToolCall
from tools import create_default_tools


def _print_tool_call(call: ToolCall) -> None:
    args = json.dumps(call.arguments, ensure_ascii=False)
    print(f"\n[tool -> {call.name}] {args}")


def _print_tool_result(call: ToolCall, result: str) -> None:
    preview = result if len(result) <= 300 else result[:300] + "... (truncated)"
    print(f"[tool <- {call.name}] {preview}")


async def _run_async(args: argparse.Namespace) -> None:
    llm = create_llm_from_env(model=args.model)
    agent = Agent(
        llm=llm,
        tools=create_default_tools(),
        max_turns=args.max_turns,
        on_tool_call=_print_tool_call,
        on_tool_result=_print_tool_result,
    )

    if args.prompt:
        answer = await agent.run(" ".join(args.prompt))
        print(f"\n{answer}")
        return

    print("vk-agent minimal REPL (type 'exit' to quit, '/clear' to reset history)")
    while True:
        try:
            user_input = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit"}:
            break
        if user_input == "/clear":
            agent.clear()
            print("History cleared.")
            continue

        try:
            answer = await agent.run(user_input)
            print(f"\n{answer}")
        except Exception as exc:
            print(f"\n[error] {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="vk-agent", description="Minimal agent loop CLI")
    parser.add_argument("prompt", nargs="*", help="One-shot prompt (starts REPL if omitted)")
    parser.add_argument("-m", "--model", default=None, help="Override model ID")
    parser.add_argument("--max-turns", type=int, default=20, help="Max loop turns per request")
    args = parser.parse_args()
    asyncio.run(_run_async(args))


if __name__ == "__main__":
    main()
