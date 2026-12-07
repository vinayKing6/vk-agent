"""极简命令行入口：支持单次执行（one-shot）与交互式对话（REPL）。

用法示例：
- 交互模式：`python main.py`
- 单次任务：`python main.py "读取 readme.md 并总结"`
- 指定模型：`python main.py -m gpt-4o --max-turns 10`
"""

from __future__ import annotations

import argparse
import asyncio
import json

from llm import create_llm_from_env
from harness import Harness
from defaults.tools import DefaultTools
from loop import Agent
from models import ToolCall
from runtime.adapters import adapt_ports
from ui import print_welcome


def _print_tool_call(call: ToolCall) -> None:
    """CLI 回调函数：在工具执行前打印工具名与参数。"""
    args = json.dumps(call.arguments, ensure_ascii=False)
    print(f"\n[tool -> {call.name}] {args}")


def _print_tool_result(call: ToolCall, result: str) -> None:
    """CLI 回调函数：在工具执行后打印截断预览，避免终端刷屏。"""
    preview = result if len(result) <= 300 else result[:300] + "... (truncated)"
    print(f"[tool <- {call.name}] {preview}")


async def _run_async(args: argparse.Namespace) -> None:
    """装配模型、工具、Agent 与 Harness，进入 one-shot 或 REPL 模式。"""
    llm = create_llm_from_env(model=args.model)
    # CLI 是装配入口：选择真实模型与默认工具，再适配成 Loop 的统一端口。
    # 更换能力时可在这里替换端口对象，Agent.run() 的调度流程无需随之修改。
    agent = Agent(
        ports=adapt_ports(llm),
        max_turns=args.max_turns,
        on_tool_call=_print_tool_call,
        on_tool_result=_print_tool_result,
    )
    # P1.6：CLI 显式选择默认 Prompt + 透传 Context，不改变原有指令和工具。
    # 仅调用 bare(agent) 或 Harness(agent) 时不装默认栈；Loop 无需识别默认组件。
    # P1.8：默认工具和论文工具经过相同 tools() 登记入口，owner 由装配器赋值。
    harness = Harness.default(agent).use(DefaultTools)

    # 传入了位置参数时走 one-shot 模式：执行一次即退出
    if args.prompt:
        answer = await harness.run(" ".join(args.prompt))
        print(f"\n{answer}")
        return

    # 未传 prompt 时进入交互式 REPL 多轮对话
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
            # 会话历史属于 Agent；Harness 内的 Runner 复用它，清空后立即生效。
            agent.clear()
            print("History cleared.")
            continue

        try:
            answer = await harness.run(user_input)
            print(f"\n{answer}")
        except Exception as exc:
            print(f"\n[error] {exc}")


def main() -> None:
    """解析命令行参数并启动异步事件循环。"""
    parser = argparse.ArgumentParser(prog="vk-agent", description="Minimal agent loop CLI")
    parser.add_argument("prompt", nargs="*", help="One-shot prompt (starts REPL if omitted)")
    parser.add_argument("-m", "--model", default=None, help="Override model ID")
    parser.add_argument("--max-turns", type=int, default=20, help="Max loop turns per request")
    args = parser.parse_args()
    print_welcome()
    asyncio.run(_run_async(args))


if __name__ == "__main__":
    main()
