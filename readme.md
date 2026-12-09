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
P1.1 端口层负责适配调用；P1.3/P1.4 的外部 Harness 进一步接入观察与请求变换。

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

已完成 P1.3 最小扩展入口。CLI 通过 `Harness → DefaultRunner → Agent`
执行，用户扩展需要显式挂载；也可以在 Python 装配代码中启用自己的扩展类：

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
新建扩展实例，成功完成整个任务后按解析顺序各通知一次。`after_run` 只接收包含
输入和回答的只读事件，返回值不会替换回答；未在 `hooks` 声明的方法不触发。
Loop 异常时不发送成功通知；回调异常向上传播并停止后续回调，不重试已完成任务。
这是 §3.5 类入口的第一步；trace/services 与自动发现仍未实现，生命周期见 P1.8，
单个 Context 策略的替换见下文 P1.5。

已完成 P1.4 请求级 Context：每次模型推理前执行 `ContextPolicy.build(request)`，
默认 `PassThroughContext` 原样返回请求。扩展也可订阅 `build_request` 添加提示：

```python
from dataclasses import replace
from runtime.ports import ModelRequest

class ChineseHint(Extension):
    id = "chinese_hint"
    hooks = ("build_request",)

    async def build_request(self, request: ModelRequest) -> ModelRequest:
        return replace(request, system=request.system + "\n请使用中文回答。")

harness = Harness(agent).use(ChineseHint)
answer = await harness.run("概括项目结构")
harness.unuse(ChineseHint)  # 下一次请求不再注入提示
```

`ContextModel` 包装模型端口，先深拷贝消息和工具 Schema，再执行请求变换；
临时提示不会直接写入 `agent.messages` 或 `agent.system_prompt`。模型生成的回答
仍正常保存，因此已生成的历史内容不会因卸载扩展而被删除。
`build_request` 可与 `after_run` 同时声明，并使用同一个本次运行实例；前者每次推理
执行，后者每个成功任务执行一次。多个请求 Hook 按解析顺序组合，这不是 P1.5 的
单端口提供者替换。`unuse(Class)` 更新下次运行配置，活动会话的工具注销和资源释放由 close 负责。
策略异常或无效返回值会使请求失败；Runner 在成功、异常和取消时恢复原端口。
同一 Agent/Harness 当前仅支持串行运行。直接使用 Runner 时也可显式传入策略：
`await DefaultRunner(agent).run("任务", context=MyContext())`。

已完成 P1.5 `context.policy` 单提供者替换。提供者实现 `async build(request)`，
并声明 `provides=("context.policy",)`；替换者声明 `replaces=("context.policy",)`，
该声明同时表示提供能力，无需再次写 provides：

```python
class ContextA(Extension):
    id = "context_a"
    provides = ("context.policy",)

    async def build(self, request: ModelRequest) -> ModelRequest:
        return replace(request, system=request.system + "\n提示 A")

class ContextB(Extension):
    id = "context_b"
    replaces = ("context.policy",)

    async def build(self, request: ModelRequest) -> ModelRequest:
        return replace(request, system=request.system + "\n提示 B")

harness = Harness(agent).use(ContextA).use(ContextB)
answer = await harness.run("任务")  # 只注入提示 B
harness.unuse(ContextB)
answer = await harness.run("任务")  # 恢复提示 A
```

裸 Harness 的第一个显式提供者接管保底透传策略；已有正式提供者时，未声明 replaces 的第二提供者
在 `use()` 阶段报错，不静默覆盖。配置校验成功后才更新绑定，失败时保留原配置。
P1.5 阶段仅支持 context.policy；P1.7 的新增端口与多接口装配见下文。
每次推理先执行选中提供者的 `build()`，再按顺序执行所有已挂载的 `build_request`
Hook。替换只改变策略槽位，A 若仍挂载，其显式 Hook 继续执行；要移除整个 A，
需调用 `unuse(ContextA)`。未重写 async build、未声明端口或返回无效请求会报错。
卸载后重新解析剩余配置，最终可回退到默认透传策略；运行中的快照不随配置切换改变。

已完成 P1.6 默认能力组合，CLI 现使用 `Harness.default(agent)`：

```python
bare = Harness.bare(agent)        # 不安装 defaults/ 的组件，等价于 Harness(agent)
default = Harness.default(agent)  # 安装固定 Prompt 渲染器和默认透传 Context

# ContextB 在上例中声明 replaces=("context.policy",)。
default.use(ContextB)             # 只替换 Context，DefaultPrompt 继续执行
answer = await default.run("任务")
default.unuse(ContextB)           # 恢复 DefaultContext，Prompt 保持不变
```

`defaults/__init__.py` 的不可变类清单是默认组合的唯一装配入口。每个 Harness
拥有自己的基础绑定表，每次运行新建组件实例；`default()` 本身不创建模型、工具
或活动组件实例，仍需传入已装配的 Agent。同一个 Agent 不应同时被多个入口并发执行。
默认请求顺序是 `DefaultPrompt.render → 选中的 Context.build → build_request Hooks`。
DefaultPrompt 当前只渲染已有 system 的一个固定片段，保持原文（包括空串和空白），
不覆盖自定义指令；DefaultContext 复用透传算法。bare 不装这两个组件，但不清空
原 Agent 已有的提示、历史或显式工具。默认栈已有正式 Context 提供者，因此替换
它需声明 replaces；仅 provides 会报冲突。卸载后从当前 Harness 的基础栈恢复绑定。
默认栈仍不包含 Memory、Skill 或权限组件，Prompt 制品版本管理也尚未实现。

已完成 P1.7 新增能力与多接口单类，当前支持以下最小契约：

| 端口 | 实现方法 | 实际消费位置 |
| --- | --- | --- |
| `prompt.policy` | 同步 `render(system) -> str` | 每次推理前渲染系统指令 |
| `context.policy` | 异步 `build(request) -> ModelRequest` | 每次推理前构造请求 |
| `skill.policy` | 异步 `select(query) -> tuple[str, ...]` | 每个用户任务选择一次文本片段 |
| `learning.policy` | 异步 `propose(view) -> tuple[LearningProposal, ...]` | 模型任务成功后调用一次 |

`provides` 新增声明的能力，`replaces` 明确接管已有端口；它们不移除未声明的
其他绑定。只添加 learning.policy 不需要替换 skill.policy。一个类也可同时提供两者：

```python
from runtime.ports import LearningInput, LearningProposal

class SkillAndLearning(Extension):
    id = "skill_and_learning"
    provides = ("skill.policy", "learning.policy")

    async def select(self, query: str) -> tuple[str, ...]:
        return ("先给出结论，再解释依据。",)

    async def propose(self, view: LearningInput) -> tuple[LearningProposal, ...]:
        return (LearningProposal(text="检查未来回答是否给出了依据。"),)

harness = Harness.default(agent).use(SkillAndLearning)
answer = await harness.run("概括项目结构")
proposals = harness.last_proposals
```

每次运行一个类只实例化一次，多个端口及它声明的 Hook 都使用该实例；跨运行不复用。
顺序为 `select（一次）→ render → 注入所选片段 → build → 请求 Hooks → 模型`，
工具闭环中的每次推理都重建请求副本；成功后 `propose（一次）→ after_run`。
学习不再借助 after_run 自动触发第二次。所有回调成功后才保存本轮 last_proposals，
下次运行开始先清空，避免失败后误读旧提案；回答仍返回字符串。
选择结果、Prompt 和提案都有最小返回值检查，策略异常直接传播，不重试任务。

四个端口都有固定消费位置；例如声明 planning.policy 会在 use() 阶段报缺少
consumer/interface contract，配置不会半挂载。Skill 目前只是显式策略返回的文本片段，
不读取 SKILL.md；LearningProposal 只在内存中保存，不执行评测、落盘、采用或发布。
这些接口不包含完整 Trace/services；默认组合仍只有 Prompt 和 Context。
P1.7 的多端口局部替换已在 P1.9 加入原子组合校验，规则见下文。

已完成 P1.8 生命周期与归属。原来的 `await harness.run("任务")` 现在自动完成
`build → 执行 → close`，也可显式控制单次会话：

```python
harness = Harness.default(agent).use(MyExtension)
async with await harness.build() as run:
    print(run.tool_owners)  # 工具名 → owner 的诊断副本
    print(run.hook_owners)  # Hook 名 → owner 列表的诊断副本
    answer = await run.run("任务")
# 离开作用域后 run.closed 为 True，工具和 Hook 登记已清空。
```

每个 build 创建一批私有实例；一个会话仅执行一次用户任务。扩展可实现同步
`tools() -> tuple[Tool, ...]` 和异步 `close()`：工具 handler 可绑定本实例，
关闭时释放该实例持有的文件、连接或缓存。工具 owner 由装配器使用扩展 id 赋值，
覆盖工具自报 owner；同名工具（包括与调用方工具冲突）报错，不覆盖。
Hook 在 build 时也按 owner 固定登记。重复扩展 id 会拒绝，避免不同实例共用归属。

`unuse(Class)` 不热改已构建的会话，下一次 build 不再创建该 owner 的工具/Hook。
close 先注销本会话的入口，再逆序尝试每个已构造组件的 close；重复关闭是空操作。
构建失败、运行异常、Hook 异常或取消均触发自动清理，运行异常仍为主错误，清理错误
保留在异常原因链中；清理失败不会跳过其他组件。构造函数抛错前自身取得的资源仍需
由该构造函数处理。使用裸 `await harness.build()` 时，调用方必须关闭会话，或使用
上述 async with；`await harness.close()` 可关闭当前未执行中的会话。运行中应先取消
并等待运行任务，不能通过 close 在工具执行中途撤销资源。

CLI 显式挂载 `defaults.tools.DefaultTools`，其 tools() 复用原三个文件/Shell 工具，
与论文工具经过相同登记入口。`Harness.default(agent)` 本身仍只配置 Prompt/Context，
不会额外替调用方选择模型和工具。调用方 Registry 不被修改，Registry 适配器提供
本次定义快照；自定义 ToolPort 固定名称与 Schema，其后端状态仍由调用方负责。
owner 是归属信息，不代表权限授权；effects 元数据见 P2.1，审批与沙箱仍待后续步骤实现。

已完成 P1.9 冲突与组合解释。扩展可声明下列元数据，目标均为组件 id：

```python
class Reviewer(Extension):
    id = "reviewer"
    version = "1.0.0"
    requires = ("catalog",)  # 目标必须存在且最终活动，同时先于本扩展构造
    after = ("catalog",)     # 排序要求，目标需存在于配置中
    before = ()              # 本扩展先于这些目标
    conflicts = ()           # 不可同时活动的组件 id
    splittable = False       # 多端口包默认不可拆分
```

`use(A, B)` / `unuse(A, B)` 支持整批校验后提交。互相引用时需一起挂载；缺少依赖、
顺序目标、重复 id、声明冲突或循环依赖均会在构造前报错，原配置保持有效。
构造和 Hook 使用稳定拓扑顺序，同级按 id 排序，close 反向执行；不再依赖挂载顺序。
普通端口提供者先于显式替换者；多个显式替换者无额外顺序时也按 id 排序，可用
before/after 明确先后。策略本身的调用阶段仍固定为选择→渲染/请求构造→学习→观察。

多端口扩展默认只能全部生效或全部被替换：仅替换其中一个端口会报 partial_replacement。
原扩展显式声明 splittable=True 才允许保留其他能力；全端口被替换的不可拆分包
进入休眠，本次不构造它，不登记它的工具和 Hook。配置仍保留该类，卸载替换者可恢复。
单端口扩展被替换后继续保留显式 Hook 的既有行为不变。依赖休眠包会被拒绝。

```python
report = harness.explain_bindings()
print(report["context.policy"])
# {'provider': 'my_context', 'version': '1.0.0',
#  'reason': 'replaces default.context',
#  'history': ('default.context', 'my_context')}

async with await harness.build() as run:
    print(run.explain_bindings())  # 本次快照，后续配置修改不改变它
    answer = await run.run("任务")
```

报告是纯数据副本，关闭后仍可核对。`AssemblyError` 兼容 ValueError，并提供
`error.detail.code/message/extensions/ports` 和 `as_dict()`，便于区分依赖、冲突与契约错误。
version 当前用于报告，不代表已实现版本范围求解、API 迁移、持久 Spec 或运行中热重载。

已完成 P2.1 工具 effects/owner/资源解析器声明，定义集中在 `tools.py`：

```python
from tools import Tool

tool = Tool(
    name="save_and_upload",
    description="保存文件并上传",
    parameters={"type": "object"},
    handler=save_and_upload,  # 调用方提供的同步或异步执行函数
    effects={"write", "network"},
    resource_resolver=lambda args: ("file:" + args["path"], "url:" + args["url"]),
)
```

effects 可声明 read/write/exec/network/message 的任意组合；输入 set 会复制为
frozenset。`None` 表示未知，空集合表示明确声明无副作用，两者不同；未声明不能
推断为 read。注册时检查声明形状及拼写，资源解析器必须为同步 callable 或 None。
owner 沿用 P1.8 规则，由装配器使用真实扩展 id 赋值，覆盖工具自报 owner。
`tool.metadata()` / `registry.metadata()` / `run.tool_metadata` 提供内部诊断副本：
effects 未知时为 None，`has_resource_resolver=False` 表示没有声明解析器。
元数据不会进入发给模型的工具 Schema；注册、快照和工具视图均保留声明。

默认 read_file 声明 read，write_file 声明 write；任意 Shell 命令的完整副作用
不能仅凭名称推断，因此 run_shell 的 effects 保持未知。P2.1 阶段只保存解析器引用；
当前 P2.3 已给默认文件工具绑定路径解析器，并在执行前调用，详见下文。
声明是工具作者提供的信息，不构成沙箱或执行授权。

已完成 P2.2 工具入参 Schema 校验。新增运行依赖 `jsonschema` 与 `referencing`，
更新代码后先执行 `python -m pip install -r requirements.txt`。
实现位于约定的 `runtime/gateways.py`：注册工具时检查 Schema 定义，调用工具时
先校验参数，失败则直接返回 `schema_error` 字符串结果，不进入 handler。
Registry 的直接调用和适配器都有校验；通过 Harness 使用的自定义 ToolPort 也会
按本次公开的 Schema 校验后再转发。直接注入裸 Agent 的任意 ToolPort 仍需自行履行执行契约。

```python
call = ToolCall("c1", "read_file", {"file_path": 42})
result = await tool_port.execute(call)
# JSON 字符串结果示意：
# {"error": "schema_error", "tool_call_id": "c1", "tool_name": "read_file",
#  "message": "42 is not of type 'string'", "path": ["file_path"]}
```

Loop 沿用原接口写回错误和 tool_call_id，模型可以修正后再次调用；没有重试工具执行。
Registry 直接 execute 可用 `tool_call_id=` 传入 ID，不传时诊断字段为 null。
校验不会把字符串数字转成数值，也不会注入 default。支持缺省或显式 Draft 2020-12，
包括 required、类型、嵌套对象/数组、约束、组合与本地 `$defs/$ref`；其他显式方言拒绝。
format 保持默认注解语义，未启用额外格式断言。外部引用不自动检索，无法解析则失败，
不会绕过校验执行。Python 非 JSON 值、NaN/Infinity 和非对象顶层参数会拒绝。

额外字段按 JSON Schema 的 additionalProperties 规则处理；默认三个工具显式设为 false。
Schema 导出与编译都使用副本，快照内校验规则和模型看到的声明保持一致。
合法参数的原同步/异步 handler、未知工具与运行错误语义保持兼容。
P2.2 只处理参数合法性；当前 P2.3 继续接入资源解析。路径授权、审批、预算或恢复尚未实现。

已完成 P2.3 标准 `EffectRequest`。本步把“参数形状合法”继续解释成
“哪个 owner 的工具，以什么参数，对哪些资源产生哪些效果”，执行链为：

```text
ToolCall → Schema 校验 → 资源解析 → EffectRequest → handler → 工具观察 → 模型继续
```

- `runtime/ports.py`：定义只读请求，包含 call ID、工具名、真实 owner、effects、
  resources 和参数 JSON 快照。`request.arguments` 每次返回独立副本，修改它不影响请求。
  `resources=None` 表示未知，`()` 表示明确声明没有资源；effects 的 None/空集合规则相同。
- `defaults/tools.py`：`FileToolAdapter` 解释默认 `file_path`，创建时固定 `base_path`
  （默认当前目录）；展开 `~`、规范相对/绝对路径、处理 `.`/`..` 和已存在的符号链接，
  统一产出 `Path.as_uri()` 的文件 URI。解析与读写执行使用同一套路径规则。
  不存在的写入目标也可描述，解析本身不会创建父目录、写文件或调用 handler。
- `runtime/gateways.py`：通用组装器调用工具自己的同步解析器，只接受非空字符串 tuple，
  保序去重。它不猜测论文业务 ID 的含义，也不把任意资源字符串当文件路径。
  解析器异常或非法返回值产生带 call ID 的 `resource_error`，handler 不执行。
- `tools.py`：Registry 的 `resolve_effects()` 可独立查看请求；`execute()` 先校验/解析，
  再用请求绑定的参数副本执行。注册、Schema 导出和快照不会调用解析器。
  `runtime/adapters.py` 提供按 `ToolCall` 调用的同名查看接口，Loop 保持不变。

在项目虚拟环境中可以直接试验解析，以下代码不会写入文件：

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from models import ToolCall
from runtime.adapters import ToolRegistryAdapter
from tools import create_default_tools

with TemporaryDirectory() as directory:
    root = Path(directory).resolve()
    port = ToolRegistryAdapter(create_default_tools(base_path=root))
    request = port.resolve_effects(ToolCall("write-1", "write_file", {
        "file_path": "./note.txt", "content": "P2.3 hello",
    }))
    print(request.owner)       # caller；Harness 挂载 DefaultTools 时为 default.tools
    print(request.effects)     # frozenset({'write'})
    print(request.resources)   # (root / 'note.txt').as_uri() 所组成的单元素 tuple
    assert request.resources == ((root / "note.txt").as_uri(),)
    assert not (root / "note.txt").exists()
```

跑完整链路的测试：

```bash
python -m unittest discover -s tests -p 'test_effect_requests.py' -v
```

其中 `test_default_harness_write_read_loop_uses_one_canonical_file` 使用正式的
`DefaultTools → Harness → Agent` 链路：脚本模型提出写 `./note.txt`，真实 handler
写入临时目录；下一轮按绝对路径读取，真实读取结果 `P2.3 hello` 回写模型，
最终输出“文件内容是 P2.3 hello”。测试同时检查写、读回执的调用 ID。
另一个扩展测试让非法 memory ID 解析失败、回写 `resource_error`，下一轮合法 ID
只执行一次 handler。模型响应预先编排，验证运行时链路，不代表真实模型推理效果。

本步尚不接权限或审批；合法资源请求仍沿原行为执行。`base_path` 只是相对路径基准，
不是访问上限；`resolve()` 不等于沙箱，也不解决解析与执行之间符号链接变化的竞态。
这些真实范围与执行边界留给 P2.8 Host/后端。Shell 的 effects/resources 仍为 None，
没有解析器的旧工具也保留未知，后续权限策略必须显式处理。
任意外部 ToolPort 的后端语义仍由该实现负责，本步的资源解析保证作用于 Registry 工具，
包括 Harness 登记的默认/扩展工具及调用方 Registry 快照。

参考源码是 `kitagent-proto/src/agent_runtime/core/sandbox/base.py` 的
`SandboxRuntime.read_text/write_text`，配合 `sandbox/models.py` 的
`ReadRequest/WriteRequest`：借鉴“结构化请求与执行分离”的边界；本项目的
统一 `EffectRequest`、资源 URI 与解析错误回写为自身设计，没有迁移其沙箱实现。

已完成 P2.4 默认权限基线。新增 `defaults/permission.py`，先独立判断 P2.3 的
`EffectRequest`，不修改 Loop、Registry 或 Harness 的实际执行行为。
公共 `PermissionDecision`、冻结 `PermissionVerdict` 和 `PermissionPolicy.decide()`
定义在 `runtime/ports.py`。策略返回裁决与原因码，不调用 handler、不弹出审批界面。

| 请求 | readonly | ask（默认） | auto |
| --- | --- | --- | --- |
| 已知资源，只有 read 或明确无副作用 | ALLOW | ALLOW | ALLOW |
| 已知 write/exec/network/message，或含这些效果的混合调用 | DENY | ASK | 完整匹配一条明确授权则 ALLOW，否则 ASK |
| effects=None 或 resources=None | DENY | ASK | ASK，授权不能解锁未知 |
| 非法效果名、错误声明形状或空身份 | DENY | DENY | DENY |

`effects <= {"read"}` 检查整个集合，所以 `{read, write}` 不算只读。
`None` 不会被转成空集合：未知与明确声明没有副作用/资源保持区分。
`ASK` 仅表示需要后续审批；`ABSTAIN` 预留给 P2.5 owner 策略，不等于允许，
默认策略总会给出 ALLOW/DENY/ASK 之一。裁决合并尚未实现。

auto 的 `PermissionGrant` 同时匹配真实 owner、精确工具名，并覆盖请求中的全部
effects 与全部 resources。资源按规范标识逐项匹配，不猜测路径前缀或通配符，
也不把多条局部授权拼成一个更大的授权。授权配置复制并冻结调用方集合。
readonly 不能被 grant 解锁，ask 也不会因为 grant 而跳过确认。

以下例子可在项目虚拟环境的 Python 中直接运行：

```python
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from defaults.permission import DefaultPermission, PermissionGrant
from tools import create_default_tools

async def demo():
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        registry = create_default_tools(base_path=root)
        requests = {
            "read": registry.resolve_effects("read_file", {"file_path": "note.txt"}),
            "write": registry.resolve_effects("write_file", {
                "file_path": "./note.txt", "content": "P2.4 hello",
            }),
            "shell": registry.resolve_effects("run_shell", {"command": "echo hello"}),
        }
        for mode in ("readonly", "ask", "auto"):
            policy = DefaultPermission(mode=mode)
            for name, request in requests.items():
                verdict = await policy.decide(request)
                print(mode, name, verdict.decision.value, verdict.reason)

        grant = PermissionGrant(
            owner="caller", tool_name="write_file", effects={"write"},
            resources={(root / "note.txt").as_uri()},
        )
        verdict = await DefaultPermission(mode="auto", grants=(grant,)).decide(requests["write"])
        print("auto with grant:", verdict.decision.value, verdict.reason)
        print("file exists:", (root / "note.txt").exists())  # False；本步没有执行文件写入

asyncio.run(demo())
```

这条示例链路是 `工具参数 → Schema → 规范资源 → EffectRequest → 默认策略 → 裁决`。
读取在三种模式下均为 allow；写入分别为 deny/ask/ask；Shell 因效果未知为
deny/ask/ask。加上精确写入授权后 auto 返回 allow，但文件仍不存在。
`ALLOW` 是本策略的意见，尚非 Host 授权；`readonly` 只读基线也不表示任意路径
都可读。P2.6 才把裁决接到执行前统一消费，P2.7 实现审批，P2.8 加 Host 上限。
当前 CLI 没有权限模式开关，`Harness.default()` 也尚未装配 permission.policy。

独立验证：

```bash
python -m unittest discover -s tests -p 'test_permission.py' -v
```

参考 `kitagent-proto/src/agent_runtime/core/permissions/policy.py` 的
`PermissionDecision/evaluate`（裁决与执行分离），以及
`claude-code-proto/examples/settings/settings-strict.json` 的 ask/deny 配置边界。
参考文件没有完整实现本项目三个模式；这里的模式、EffectRequest 规则与精确授权
均是本项目实现，没有复制 Shell 正则或工具名白名单，也没有引入新依赖。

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
