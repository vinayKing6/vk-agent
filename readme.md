# vk-agent

面向自进化研究的最简 Agent Harness，当前已实现协议无关的模型—工具循环。

已完成学习路线 P1.1：Loop 通过 `runtime/ports.py` 中的 `ModelPort.infer()`
和 `ToolPort.execute()` 调用模型与工具。`runtime/adapters.py` 将现有
`LLMClient.complete()`、`ToolRegistry` 原样接入，CLI 使用显式装配：

```python
from loop import Agent
from runtime.adapters import adapt_ports

agent = Agent(ports=adapt_ports(llm, registry))
```

原来的 `Agent(llm=llm, tools=registry)` 构造方式仍可使用；也可直接注入
`RunPorts(model=自定义模型端口, tools=自定义工具端口)`。两种构造方式不能混用。
当前端口层仅适配调用，尚未接入 Hook、存储或后续 Harness 能力。

已完成 P1.2 外层 Wrapper，默认 Runner 的独立用法如下：

```python
from runtime.runner import DefaultRunner

runner = DefaultRunner(agent)
answer = await runner.run("概括项目结构")
```

`DefaultRunner.run()` 只委托一次 `Agent.run()`，原样返回回答与传播异常。
消息历史保存在传入的 Agent 中，连续调用保留上下文；`agent.clear()` 清空历史。
调用链为 `CLI → DefaultRunner → Agent Loop → Model/Tool Ports`。
参考 kitagent 的 `ExecutionEngine` 执行边界划分，本步尚未迁移恢复、事件或结构化结果。

已完成 P1.3 最小扩展入口。CLI 当前通过 `Harness → DefaultRunner → Agent`
执行，默认不挂载扩展；也可以在 Python 装配代码中显式启用自己的扩展类：

```python
from harness import AfterRunEvent, Extension, Harness

class EchoExtension(Extension):
    id = "echo"
    hooks = ("after_run",)

    async def after_run(self, event: AfterRunEvent) -> None:
        print(f"[echo] {event.answer}")

harness = Harness(agent).use(EchoExtension)
answer = await harness.run("概括项目结构")
```

`use()` 接收无参构造的扩展类，保存到当前 Harness 的局部配置列表；每次 `run()`
新建扩展实例，成功完成整个任务后按挂载顺序各通知一次。`after_run` 只接收包含
输入和回答的只读事件，返回值不会替换回答；未在 `hooks` 声明的方法不触发。
Loop 异常时不发送成功通知；回调异常向上传播并停止后续回调，不重试已完成任务。
这只是 §3.5 类入口的第一步，尚不支持 trace/services、端口替换、自动发现或 build/close。

## 安装与配置

在项目根目录执行（需要 Python 3.10 或更高版本）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`，填写模型服务提供的 API Key、兼容接口地址和模型名称。
例如使用 OpenAI-compatible 服务：

```dotenv
OPENAI_API_KEY=填写你的密钥
OPENAI_BASE_URL=填写服务提供的兼容接口地址
MODEL=填写模型名称
```

也支持 `.env.example` 中的 Anthropic-compatible 配置。
`.env` 不纳入版本管理；不要把真实密钥写进示例文件。

## 运行例子

先体验一次文件读取和回答：

```bash
python main.py "请调用 read_file 读取 readme.md，用中文概括本项目当前已经实现的能力。"
```

启动时会显示从原型迁移的倾斜 VK 标识和 `vk-agent` 标题；
支持 ANSI 的交互终端还会显示颜色和斜体标题。

进入持续对话：

```bash
python main.py
```

输入 `exit` 退出，输入 `/clear` 清空对话历史。
可用 `--max-turns 10` 设置每次请求最多调用模型的轮数，`-m` 覆盖模型名。

## 离线检查

```bash
python3 -m unittest discover -s tests -v
python3 main.py --help
```

欢迎标识参考 `vk-agent-proto/agents/ui.py`；原型的 MIT 许可见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
