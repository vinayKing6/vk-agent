# vk-agent：最简 Agent Loop、机制策略分离与通用 RSI Harness

> **定位**：面向工程实践、论文复现与消融实验的通用 Agent Harness。在协议无关的最简 agent loop 上组装可替换的机制与策略，以统一的轨迹、制品、评测和发布契约支持 RSI（Recursive Self-Improvement）。
>
> **核心思想**：Loop 只负责“模型提出动作 → 执行动作 → 回写观察 → 继续或结束”；机制提供“能做什么、如何执行”，策略决定“何时做、选择什么、分配多少资源”。Context、Memory、Skill、工具、权限、通讯、规划、模型路由和进化都遵守这一分离。
>
> **组织原则**：`runtime/` 放公共执行原语，`defaults/` 放参考机制与基线策略。**一篇论文一个独立入口类，默认一个目录；小实验也可一个 `.py`**。论文的算法、工具、权限、Prompt 和实验配置均留在自己的包内，不按研究维度拆到全局目录。一个类可以实现多个能力接口，接口分离不要求文件或类分离。
>
> **文档状态（2026-12-09）**：本文为目标架构。当前已完成 P0、P1.1（最小端口及旧接口适配）、P1.2（默认 Runner 包装层）、P1.3（显式扩展类及成功结束观察回调）、P1.4（Context 请求变换及提示卸载）、P1.5（context.policy 显式替换）、P1.6（默认 Prompt/Context 组合）、P1.7（新增能力与多接口绑定）、P1.8（生命周期与工具/Hook 归属）、P1.9（依赖、原子冲突与绑定解释）、P2.1（工具副作用与资源元数据）、P2.2（工具入参 Schema 校验）、P2.3（标准 EffectRequest 与规范文件资源）及 P2.4（独立默认权限基线），其余目录、类型及 API 仍为待实现设计。前次设计检查覆盖五个本地 `*-proto` 的相关源码；参考实现不等于已迁移，也不构成真实模型效果证据。

## 1. 检查结论与设计约束

### 1.1 当前代码与目标的差距

根目录现有 `models.py`、`llm.py`、`tools.py`、`loop.py`、`main.py` 和 `tests/test_loop.py`。`Agent.run()` 已是模型—工具循环，协议适配集中在 `llm.py`，适合作为起点。但尚无本文设计的 Harness、端口装配、权限边界、状态隔离或 RSI 控制器。当前 `self.messages` 同时充当历史与模型上下文，后续需要拆开。本次执行 `python3 -m unittest discover -s tests -v`，现有 6 项测试全部通过；这只验证当前基础行为，不代表目标架构已实现。

2026-12-06 P1.1 更新：新增 `runtime/ports.py` 的 `ModelPort`、`ToolPort` 和 `RunPorts`，以及 `runtime/adapters.py` 的 LLM/Registry 适配器；Loop 改为调用 `infer/execute`，CLI 显式注入端口，同时兼容原构造方式。13 项离线测试全部通过，涵盖请求/响应透传、消息历史、回调、错误及原有闭环。此处仅完成最小端口适配，未实现后续 Harness 装配、Hook 或存储。

2026-12-06 P1.2 更新：新增 `runtime/runner.py` 的 `DefaultRunner(agent)`，仅委托一次原 `Agent.run()`；CLI 的单次任务和交互对话通过 Runner 执行。消息历史仍归传入的 Agent 管理，清空操作继续使用 `agent.clear()`。16 项离线测试全部通过，新增覆盖直接与包装路径的请求、回答、历史、工具及回调等价性，以及异常透传和轮数上限。本步仅借鉴 kitagent 的执行边界划分，尚未迁移其恢复、事件或结构化结果契约。

2026-12-06 P1.3 更新：新增 `harness.py`，通过 `Harness(agent).use(ExtensionClass)` 显式挂载类，每次运行新建扩展实例；仅支持 `id`、`hooks` 和 `after_run(AfterRunEvent)`。成功后按挂载顺序通知一次，事件只含输入/回答，回调返回值不替换回答；模型或回调异常向上传播。CLI 接入空 Harness，Loop 与默认 Runner 无需修改。22 项离线测试通过（新增 6 项），验证工具闭环等价性、订阅声明、实例隔离、异常及配置校验。§3.5 的 trace/services、replaces/provides 等完整接口仍为后续目标。

2026-12-06 P1.4 更新：`runtime/ports.py` 新增 `ModelRequest` 与最小 `ContextPolicy.build(request)`，`runtime/context.py` 提供默认透传策略与 `ContextModel` 装饰器。Runner 在一次运行内临时包装模型端口，finally 恢复；Loop 不修改。Harness 接入 `build_request` 请求 Hook 与 `unuse(Class)`，只变换请求副本，卸载后下一次请求不再注入提示。29 项离线测试通过（新增 7 项），覆盖透传、提示可见及卸载、历史/Schema 深拷贝隔离、异常与取消恢复。当前不支持同一 Agent 并发运行，未实现 P1.5 的端口替换表及完整 ContextInput/Services。

2026-12-06 P1.5 更新：`harness.py` 增加仅识别 `context.policy` 的局部绑定表；显式 `provides` 提供能力，`replaces` 同时提供并替换该能力。已有提供者时第二提供者缺少替换声明则在挂载时报错，候选配置校验成功后才更新。选中策略先执行 `build()`，再执行已有请求 Hook；替换只影响端口，不移除其他显式 Hook。卸载时重建绑定，运行快照保持不变。37 项离线测试通过（新增 8 项）。本步不支持其他端口、多端口依赖或完整生命周期。

2026-12-07 P1.6 更新：新增 defaults/ 中的固定 DefaultPrompt 渲染器、DefaultContext 透传组件及不可变类清单。Harness.bare(agent) 保持裸构造，Harness.default(agent) 只负责装配；每次运行新建组件实例。默认请求按 Prompt→Context→请求 Hook 执行，替换 Context 保留 Prompt，卸载后恢复当前基础栈。CLI 使用默认组合，Loop/Runner 无修改。45 项离线测试通过（新增 8 项）。当前仍需显式注入 Agent，尚未实现全部默认能力、通用 PromptPolicy 或多端口扩展。

2026-12-07 P1.7 更新：Harness 将 provides/replaces 扩展到 Prompt、Context、Skill 选择和学习提案四个已知端口；同一类在一次运行中只有一个实例，可同时提供多个端口并参与 Hook。新增 learning.policy 不改动已有 skill.policy。任务前 select 一次，逐次请求按 render→片段注入→build→请求 Hook 执行，成功后 propose 一次再通知 after_run；结果仅保存为本次成功运行的内存 last_proposals，不落盘或发布。未知必要端口在装配时报缺少 consumer/interface contract。56 项离线测试通过（新增 11 项）。默认栈仍只有 Prompt/Context，完整 Skill、学习算法、Trace/services、多端口原子冲突与生命周期留给后续阶段。

2026-12-07 P1.8 更新：Harness.build/close 构建并释放一次任务的 HarnessRun，原 run 自动执行完整生命周期；扩展 tools()/close() 与工具/Hook 按 owner 登记，默认工具也走统一入口。调用方 Registry 不被修改，同名工具和重复 owner 报错，活动会话保持快照。关闭先注销入口再逆序释放全部已构造组件，失败与取消也清理，原运行错误保留清理原因链。68 项离线测试通过（新增 12 项）。owner 不代表权限，effects/沙箱仍待 P2；手动 build 需 close 或 async with，构造函数抛错前的资源由自身清理。

2026-12-07 P1.9 更新：新增稳定依赖图排序、requires/before/after/conflicts 和多端口 splittable 校验；普通提供者先于替换者，同级按 id 排序。多端口包默认拒绝半替换，完全替换后休眠并撤销本次工具/Hook，显式允许拆分才可保留部分能力。use/unuse 支持批量原子配置，循环或缺失依赖在构造前失败，活动 Run 不热重载。Harness/HarnessRun.explain_bindings 返回提供者、版本、原因和替换链副本，AssemblyError 提供结构化 code。80 项离线测试通过（新增 12 项），P1 九步完成；版本范围求解、持久 Spec 和 API 迁移仍待后续阶段。

2026-12-08 P2.1 更新：Tool 增加 effects 与 resource_resolver，owner 沿用 P1.8 的装配赋值规则。效果集合可同时包含 write/network 等，None 与明确无效果的空集合区分；定义/注册时校验并保留快照，未知不推断为 read。内部 metadata 诊断沿适配器与运行工具视图透传，不进入模型 Schema。默认文件工具声明 read/write，任意 Shell 的完整效果与默认资源解析器仍未知。89 项离线测试通过（新增 9 项）。本步仅声明元数据，入参 Schema、EffectRequest 规范资源和权限裁决留给 P2.2 之后。

2026-12-08 P2.2 更新：runtime/gateways.py 提供 Draft 2020-12 工具入参校验；Registry 注册时检查并编译 Schema，调用时先校验后执行。参数错误以含 call ID 的 schema_error 回写，原 Loop 不变；通过 Harness 的自定义工具端口也校验其公开 Schema。默认工具禁止额外字段，Schema 副本/快照隔离，不强制转换类型、不自动注入默认值、不自动检索外部引用。临时依赖环境中 100 项离线测试通过（新增 11 项），新增 jsonschema/referencing 依赖。资源解析、权限、预算和恢复尚未接入。

2026-12-09 P2.3 更新：runtime/ports.py 定义冻结 EffectRequest，统一 call ID、工具名、真实 owner、effects、resources 与独立参数快照。默认 FileToolAdapter 固定路径基准，将相对/绝对路径、点段、用户目录与已有符号链接归一为 file URI，解析与执行共用规则；不存在的写入目标可解析但不预先创建。Registry 执行前先 Schema 再资源解析，解析失败以 resource_error 回写且不进入 handler；论文解析器自行解释业务资源，未知与显式空资源区分，Shell 不推断完整资源。116 项离线测试通过（新增 16 项）。未接权限/审批，路径规范化不代表 Host 授权或沙箱，符号链接竞态仍待执行后端处理。

2026-12-09 P2.4 更新：runtime/ports.py 增加统一权限裁决、原因与策略契约，defaults/permission.py 实现独立 readonly/ask/auto。已知 read/无副作用使用只读基线；readonly 拒绝其他效果与未知，ask 对其返回 ASK，auto 仅在一条明确授权同时覆盖 owner、工具、全部效果与全部资源时自动允许已知非只读请求。未知不默认允许，空集合与 None 区分，混合 read/write 不算只读；授权按资源精确匹配，不拼接局部规则。135 项离线测试通过（新增 19 项）。本步只测试 Schema→资源请求→策略→裁决，不接 Registry/Harness/CLI 执行；统一合并、审批与 Host 仍待后续步骤。

旧设计的方向可以保留，但必须修正以下问题：

| 问题 | 后果 | 本文决定 |
| --- | --- | --- |
| 协议方法、默认算法都堆进全能 `Extension` | 只换策略也得重写机制；大型 Harness 取代大型 Agent | 轻量入口类统一装配；用小接口约束能力，一个论文类可实现多个接口 |
| 宿主底线放在可替换的 `defaults/permission` | 与“论文不能关闭底线”矛盾；全体弃权可能放行 | 不可被候选替换的 Host Envelope + 可研究的权限策略 |
| 钩子任意改共享 `ctx`，按加载顺序生效 | 无法判断实验实际改变什么，难以重放或消融 | 显式输入输出、确定顺序、冲突检查与运行快照 |
| 用 `run_override()` 逃逸默认执行路径 | 图执行、生成工具可能绕过权限、预算、轨迹 | 标准 Runner 端口，共享受控 Model/Tool/Message Gateway |
| 通讯只留给上层多 Agent 文档 | 单体期间的 steer、审批、流事件已需要通讯边界 | 本文定义最小通讯契约，上层扩展拓扑与治理 |
| 评测推迟到进化之后，要求单测证明分数上涨 | 自进化缺独立证据，合成测试被误当效果证明 | 先有评测和候选门禁，再接在线、离线改进策略 |

### 1.2 必须保持的边界

1. **Loop 的极简由依赖保证**：不导入 `defaults/`、`papers/`，不判断 `if memory/skill/paper`；不以固定行数代替职责边界。也不能把业务全部堆进 Harness。
2. **机制与策略可独立替换**：文件存储不决定该记住什么；工具注册不批准工具；总线不决定哪个 Agent 发言。
3. **实验基线是锁定配置**：`Harness.default()` 只是便捷入口；论文比较必须锁定展开后的配置与制品版本，不能依赖随代码变化的“当前默认”。
4. **状态不随插件自动共享**：注入状态目录、时钟、随机源、模型和存储；模块级注册项只保存不可变工厂描述。可变注册表和运行实例属于 Harness/Run。
5. **约束先于副作用**：真实执行统一经过权限、预算和后端边界；候选无权改评分器、宿主授权、发布门或账本。
6. **开放实验，不承诺任意论文零改核心**：已有端口覆盖的实验只新增论文包；新控制语义先用 Runner 适配，确需新公共契约时版本化升级并补契约测试。

### 1.3 三种运行形态：最简 Agent 与外部赋能

```text
Agent / Harness.bare()       = 最简 Loop + 显式注入的模型/工具端口
Harness.default()            = 上述 Agent + 默认 Context/Memory/Skill/权限等能力
Harness.default().use(Paper) = 默认组合 + 本论文声明的局部替换/附加能力
```

**默认 Agent 本身必须最简，默认 Harness 才是开箱即用的能力组合**。Agent 不发现论文、不读 SKILL.md、不选记忆、不裁决权限、不组织通讯拓扑；这些能力在其外部装配。权限网关位于真实副作用的执行端口，既不会塞进 Agent，也不会因使用裸 Agent 而被绕过。

默认能力同样用轻量扩展包装，以便单独启停和做消融。最初可只装一个 `EchoExtension` 理解赋能过程，之后一次加一种能力；不必先实现本设计的全部模块。

## 2. 总体架构与最简内核

### 2.1 分层及控制方向

```mermaid
flowchart TB
    EXP["Experiment：冻结配置、数据划分、消融矩阵"]
    RSI["RSI Controller：提案、评测、选择、请求采用"]
    ART["Candidate / Artifact Store：版本、谱系、发布与回滚"]
    ASM["Harness：解析配置、校验依赖、构建运行"]
    POL["Policy Bundle：Context / Memory / Skill / 权限 / 路由"]
    RUN["Runner：默认 Loop / 图 / 搜索 / 控制流隔离"]
    LOOP["最简 Loop：infer → execute → observe"]
    GW["Runtime Gateways：模型、工具、消息、预算、事件"]
    HOST["Host Envelope：能力、隔离环境、授权上限"]
    ADP["Adapters：模型协议、文件/沙箱、MCP、传输"]
    EXP --> RSI
    RSI <--> ART
    ART --> ASM
    POL --> ASM
    ASM --> RUN
    RUN --> LOOP
    LOOP --> GW
    RUN --> GW
    HOST --> GW
    GW --> ADP
    GW --> TRACE["Event Journal / Trace"]
    TRACE --> EVAL["Evaluator：独立评分与证据"]
    EVAL --> RSI
```

**Harness 是装配器，不是算法容器**：不实现摘要、召回、Skill 抽取、UCB 或图搜索。Runner 选择执行形态；模型、工具和消息调用使用同一组受控网关。Evaluator 在被评测 Agent 外部持有评分规则与隐藏答案。

### 2.2 Loop 的唯一职责

以下为语义伪代码，类型及方法尚未落地；用户输入由 Runner 在进入 Loop 前提交：

```python
async def agent_loop(state: LoopState, ports: RunPorts) -> RunResult:
    while True:
        await ports.checkpoint(state)  # 通用取消/预算/步数检查与安全点
        response = await ports.infer(state)
        await ports.commit(state, response)
        if not response.tool_calls:
            return Completed(response.content)
        for call in response.tool_calls:
            result = await ports.execute(state, call)
            await ports.commit(state, result)
```

`infer` 的装饰器负责 Context 构建、模型路由和响应校验；`execute` 的装饰器负责参数校验、权限、超时与结果处理；`commit` 负责事件追加和运行态投影。Loop 不知道能力来自默认实现还是论文。`checkpoint` 为 Runtime 提供安全点，不直接编码通讯策略。

默认语义是“模型无工具调用则完成”。多次反思、树搜索或图调度由相应 Runner 明确执行，不能在普通钩子中偷偷重入 `Agent.run()`。`Harness.bare()` 使用原始上下文、脚本模型或显式注入工具；接入真实副作用时仍受 Host Envelope 限制，裸核不表示无限宿主权限。

### 2.3 各维度的机制与策略

| 维度 | 机制：执行原语 | 策略：可替换决策 | 默认参考实现 |
| --- | --- | --- | --- |
| Context | 消息投影、Token 计数、制品引用、合法性校验 | 何时折叠、保留轮次、摘要结构、上下文预算 | 大结果引用 + 旧结果压缩 + 结构化折叠 |
| Memory | Record Store、索引、版本、来源、TTL 字段 | 写入、召回、合并、遗忘规则 | 文件记忆 + 有界召回，冲突保留来源 |
| Skill | 发现/解析 `SKILL.md`、读取资源、版本制品 | 匹配、加载时机、作用域、候选晋级 | 元数据检索 + `use_skill` 按需加载 |
| 工具 | Registry、Schema、执行后端、超时、结构化结果 | 可见集合、路由、并行和重试规则 | 显式 allowlist、顺序执行、写操作不自动重试 |
| 权限 | 授权上下文、裁决合并、审批绑定、沙箱执行 | `readonly/ask/auto`、论文访问控制和防御 | 保守策略，与宿主上限取交集 |
| 模型 | 协议适配、流事件、Usage、能力声明 | 模型选择、采样、故障转移、推理预算 | 单模型，失败显式记录 |
| 通讯 | Envelope、Inbox/Outbox、send/receive/ack、事件订阅 | 谁发给谁、何时注入、广播/交接/路由 | 本地队列 + 安全点消费 + 最小流事件 |
| 执行拓扑 | Runner、子运行、取消传播、共享预算 | 顺序、DAG、Debate、搜索与终止 | 单 Loop |
| RSI | 候选区、版本快照、评测调用、账本、发布事务 | 提案、变异、选择、预算分配、停止 | 初期关闭，后续显式配置控制器 |

三层折叠只是可替换的 Context 基线策略，不进入公共机制。更换 Memory 策略可以复用同一 Store；图式记忆也可提供新 Store Adapter。Memory、Skill 提交带预算与来源的上下文贡献项，交由 Context 统一构建请求，避免各模块无限追加 Prompt。

## 3. 公共契约与扩展装配

### 3.1 少量稳定数据契约

| 契约 | 必须表达的内容与约束 |
| --- | --- |
| `Message / ModelResponse / ToolCall / ToolResult` | 协议中立；消息块支持文本、图片引用、调用/结果；保留调用 ID、状态、错误码与来源。供应商信息可挂命名空间字段，不要求暴露隐藏推理 |
| `LoopState / RunContext` | 前者为运行态消息投影；后者含 `agent_id/session_id/run_id/parent_run_id/correlation_id`、隔离存储、取消令牌、预算租约和固定 Spec 引用。修改字段不产生宿主能力 |
| `RunResult / Suspension` | `completed/failed/cancelled/budget_exhausted` 等带标签终态；审批等待为非终态 Suspension，恢复不能伪装成重新运行 |
| `AgentSpec` | 纯数据：Prompt、模型配置引用、工具集合、端口绑定、扩展参数、Skill/Memory/Runner 制品引用、拓扑；`schema_version/spec_id/parent_ids` 支持迁移与多父合并 |
| `ResolvedSpec / RunManifest` | 展开默认值后的绑定、扩展顺序、代码/依赖版本、制品 hash、模型参数、数据/环境版本、state 快照、随机源；记录可变外部依赖限制。密钥仅存引用 |
| `ExperimentSpec / EvaluationPlan` | 前者声明假设、基线、可改字段、变体、学习模式和预算；后者由评测侧持有具体任务计划、评分规则、统计方法与封存访问权限。公共配置不包含隐藏答案 |
| `ArtifactRef / Candidate` | 内容寻址制品、类型、来源、作用域；候选含 base hash、变更集、父代、目标和状态。不能只用可变文件路径表示 Skill/代码版本 |
| `Event / Trace` | 追加事件含 `event_id/run_id/seq/parent_run_id/correlation_id/type/payload_ref`；Trace 是其视图。记录原始结果引用、模型可见投影、裁决、Usage、错误与最终状态 |
| `EvalResult / Evidence` | case/replicate 分数向量、反馈、metrics 及指标方向、有效性、成本、证据引用、协议版本和缺测原因；总体 scalar 只是可选派生量 |

`params` 与扩展字段必须有包自己的 Schema，不以无限共享 `dict` 隐式传状态。运行期间固定 ResolvedSpec 与学习状态快照；在线学习产生下一版本，在明确的 turn/episode 边界切换并记事件。不同候选评测不得读写同一学习目录。

### 3.2 端口分离与论文包

以下为端口形状示意，不要求第一阶段一次实现全部类型：

```python
class ContextPolicy(Protocol):
    async def build(self, view: ContextInput, services: ContextServices) -> ModelRequest: ...

class MemoryStore(Protocol):
    async def search(self, query: MemoryQuery) -> list[MemoryRecord]: ...
    async def apply(self, changes: MemoryChanges) -> MemoryReceipt: ...

class MemoryPolicy(Protocol):
    async def recall(self, view: RecallInput, store: MemoryStore) -> ContextContribution: ...
    async def propose_writes(self, trace: TraceView) -> MemoryChanges: ...

class PermissionPolicy(Protocol):
    async def decide(self, request: EffectRequest, view: PermissionView) -> Verdict: ...

class Runner(Protocol):
    async def run(self, request: RunRequest, ports: RunPorts) -> RunResult | Suspension: ...

class EvolutionPolicy(Protocol):
    async def propose(self, view: SearchView, services: ProposalServices) -> ProposalBatch: ...
    async def select(self, view: EvaluatedPool) -> Selection: ...
```

通讯、Skill、工具选择与模型路由提供同样的小接口。统一的是输入输出与行为约束；**一个论文类可以同时满足多个 Protocol**，无需为了接口拆分成多个文件、多个类。轻量 `Extension` 只提供装配约定与可选默认空实现，不承载所有能力的算法。

`ExtensionManifest` 声明 `id/version/api_version`、`provides/requires/conflicts`、顺序依赖、配置 Schema、工具/资源归属、状态 Schema/迁移及实验可变字段。它是元数据结构，可从入口类的声明生成，不要求学习阶段额外写 manifest.json。`Extension` 可作轻量装配包壳，算法仍实现各自端口。默认包与论文包遵守同一契约。

### 3.3 替换、叠加与生命周期

- **单提供者端口**：如 `context.policy`、`memory.policy`、`memory.store`、`skill.policy`、`runner`。显式 replace 绑定；每个必需端口恰有一个提供者。禁止“后 import 的自动获胜”。
- **多提供者管道**：如审查器、工具提供者、事件观察者。声明读写目标及 `before/after` 依赖；稳定拓扑排序。循环依赖、重复名称、改写冲突直接报错；无依赖时按固定 manifest ID 排序并锁入清单。
- **多端口论文**：默认原子激活/移除。若 A 同时提供 Memory 和 Skill，B 只换 Skill，要么 A 明确支持拆分，要么报告冲突；不得移除 A 后悄悄丢失 Memory。
- **替换不等于继承**：在线 Skill 算法可只新增 `learning.policy`，继续复用默认加载器；改变加载语义时才替换 `skill.policy`。
- **生命周期**：`discover → validate → resolve → build → run → close`。发现只读清单；显式启用后才导入工厂，避免扫描目录就执行论文代码。工具在 build 注册，按 owner 注销；失败需清理资源。
- **配置切换**：`.use()`/`.replace()` 构造下一份配置，不热改活动 Run；`.disable()` 重新解析依赖。不复用带可变状态的扩展实例。删除论文代码不删除已有轨迹、候选和证据。

示意 API：

```python
baseline = Harness.default().freeze()
experiment = (baseline
    .use("online_skill")                 # 局部替换 Skill 策略，复用 Catalog 机制
    .replace("memory.policy", "amem")    # 替换显式绑定
    .use("prompt_guard"))                # 叠加审查器
report = await evaluator.compare(baseline, experiment, plan)
```

目录包和单文件通过同一 `Extension`/工厂入口装配。目录可用 manifest 发现；单文件通过显式类引用启用后再导入，初期不做扫描并执行全部 Python 文件的自动发现。开放命名空间不等于动态发明无约束 Hook。

### 3.4 Hook 是局部适配器

保留可选生命周期扩展点：`before_run`、`build_request`、`after_model`、`prepare_effect`、`after_effect`、`after_run`、`on_error`、`on_close`。由 Runtime Wrapper/Runner 派发，Loop 不直接依赖扩展注册表。

变换 Hook 返回 `ContextContribution/RequestPatch/EffectProposal/ResultProjection` 等结构化结果，校验后应用；观察者只读事件。工具改名或改参后重新执行 Schema、资源与授权检查，审批绑定最终版本。结果投影保留原始引用和来源标签，不能靠摘要把不可信数据变成可信指令。

策略失败默认使运行失败，或执行预先声明的降级；UI 观测故障可隔离。核心审计或发布证据写入失败时停止后续副作用。所有结束路径必须清理资源；`after_run` 不能静默覆盖在线 Skill。侧向摘要、反思、检索模型同样走模型网关，计费且可取消。

### 3.5 论文开发者的最小接口：只写自己的一类能力

对论文作者，只暴露一个轻量入口类：`id` 标识论文，`replaces` 声明替换的端口，`provides` 声明新增端口，`hooks` 声明需要的事件。`replaces` 同时表示提供该端口；不要求再重复声明 `provides`。可选 `tools()` 默认空，`check_permission()` 默认 ABSTAIN；其他接口按声明校验，未声明的能力不会被框架猜测启用。

下面是**接口形状示意，尚不是可直接运行的 SDK**。只改变 Skill 的论文，可以在 `papers/online_skill/extension.py` 写一个类：

```python
class OnlineSkillPaper(Extension):
    id = "online_skill"
    replaces = ("skill.policy",)
    hooks = ("after_run",)

    async def select(self, query, services):
        # 文件解析、版本读取继续使用默认 Skill 机制；此处只改变选择策略。
        return await services.skill_catalog.search(query, top_k=3)

    async def after_run(self, trace, services):
        # 摘要/抽取通过受控模型服务；结果仅进入隔离候选区。
        proposal = await self.extract(trace, services.models)
        if proposal is not None:
            await services.candidates.stage(proposal, owner=self.id)

    async def extract(self, trace, model_gateway):
        ...  # 在本类实现论文的 Prompt、抽取与解析；只用网关 complete 等通用调用。
```

`services` 是本次运行注入的受控机制集合，不是可随意取全局 Harness 的服务定位器。它只提供声明且被授权的接口。正文读取/资源加载由默认 Skill Catalog 机制完成；Context 如何装入选中 Skill 也仍由默认 Context 决定。`select` 只返回选择结果，不直接修改消息历史。候选被认证并采用后，下一次运行才读取新 Skill 版本。

如果论文**只改进化算法，连 Skill 选择也不改**，就不声明 `replaces`，而声明 `provides = ("learning.policy",)` 并实现该端口的提案方法。框架注册并在学习阶段调用它；无需自己再用 after_run 重复调用。同一学习动作只通过一条注册路径触发。

```text
能力                    默认 Harness              挂载 OnlineSkillPaper 后
context.policy          DefaultContext            DefaultContext
memory.store/policy     DefaultFileMemory         DefaultFileMemory
skill.catalog           DefaultSkillCatalog       DefaultSkillCatalog
skill.policy            DefaultSkillPolicy        OnlineSkillPaper
permission.policy       DefaultPermission         DefaultPermission
runner                  DefaultLoopRunner         DefaultLoopRunner
```

`Harness.default().use(OnlineSkillPaper)` 就是上述组合，不需要继承默认 Context/Memory，也不需要复制其代码。这里传入类/工厂，Harness 每次 Run 构造私有实例，配置只保存类 ID 与可序列化参数，不复用带学习状态的活动对象。默认绑定在一个中央配置表中补齐，论文未改的槽位自然沿用。开发时可打印 `explain_bindings()` 查看“端口 → 提供者 → 版本 → 替换原因”，消融配置与最终绑定一并保存。

若论文自带工具，就在**同一个类**里按需增加 `tools()`、工具 handler、`check_permission()`。工具归属由装配器按论文 ID 标记；卸载论文时工具、审查器和 Hook 一起注销。类变大之后才在自己的包里拆 `tools.py/prompts.py`，主入口保持不变。

### 3.6 单个 `.py` 与独立文件夹的对比

| 对比项 | `papers/reflexion.py` 单文件 | `papers/online_skill/` 独立目录 |
| --- | --- | --- |
| 适合场景 | 小想法、单个 Hook、少量 Prompt 的初次验证 | 正式复现，或有专属工具/数据/配置的实验 |
| 优点 | 一眼读完，创建成本低，便于学习第一个扩展 | 算法、工具、权限、Prompt、测试和说明集中在一处 |
| 代价 | 增长后容易把配置/资源散落到外部，名字也易冲突 | 多一层目录，需要约定入口和相对资源路径 |
| 如何加载 | 显式 `module:Class`，如 `papers.reflexion:ReflexionPaper` | 显式 `papers.online_skill:OnlineSkillPaper`，可另附 manifest |
| 如何演进 | 超出一眼可读的规模，整体移入同名目录 | 先一个 extension.py，只在实际需要时内部拆文件 |
| 状态与结果 | 与目录包一样，写入注入的运行/搜索目录 | 不把可变数据混进源码包，历史证据独立保存 |

**决定：正式论文默认目录，目录内从一个类开始；轻量实验支持单文件。** 不设置“超过 150 行必须拆”等硬门槛，以是否出现资源、配置或多个独立职责决定。两种形式具有相同 ID、声明和生命周期；同名文件与目录不得同时注册。论文之间不得 import 彼此的私有实现，共用算法确有稳定需求时才提取到公共机制。

建议最初只建：

```text
papers/
├── reflexion.py                # 小实验：一个入口类
└── online_skill/               # 正式论文：仍只有一个核心类
    ├── __init__.py             # 只导出 OnlineSkillPaper
    ├── extension.py            # 算法、可选工具/权限；先集中写
    └── README.md               # 原文对应、实验运行方法
```

`prompts.py/tools.py/configs/tests` 都是按需增加，不是写第一篇论文的强制文件清单。学习阶段先显式 `.use(Class)`，复杂 manifest/自动发现留到确有多个包时再实现。

### 3.7 开放能力槽位，不限定研究方向

端口名是带命名空间的字符串，默认提供若干常见端口，不把方向硬编码为 Context/Memory/Skill 三选一。每个端口带小型接口契约，论文可声明一个或多个：

| 研究方向 | 示例端口/附加能力 | 一个论文类可负责的内容 |
| --- | --- | --- |
| Context/Memory/Skill | context.policy、memory.policy/store、skill.policy、learning.policy | 检索、折叠、结构记忆、技能抽取或晋级 |
| 工具与模型 | tools.selection、model.routing | 动态工具选择、模型路由、采样/重试策略 |
| 规划与反思 | planning.policy、reflection.policy | 中间计划、反思决策及相应 Hook |
| 图/搜索/协作 | runner、message.routing | 图执行、树搜索、消息调度和终止规则 |
| 权限与安全 | permission.policy、多提供者 security.reviewers | 专属资源约束、注入检测、信息流权限实验 |
| RSI 外循环 | evolution.proposer/selector、evolution.runner | 候选生成、前沿选择、预算策略或整个外循环 |
| 新方向 | paper.<id>.<capability> | 先注册实验接口与适配器；稳定后再考虑公共化 |

**声明端口还需要有调用方**：仅把 `planning.policy` 写进清单并不会自动获得规划能力。论文需提供把它连接到既有 Wrapper/Hook 的适配，或者提供消费该接口的 Runner；装配时检查 consumer/契约版本，未消费的必要能力报错。共享 Gateway 的约束仍生效。

“热插拔”在第一版指配置可替换、下一次 Run 重新装配；不等于运行中导入未知代码或热改活动上下文。多端口论文与另一论文冲突时明确报错；组合需经过依赖检查与消融实验，不能承诺所有论文可任意叠加。

## 4. 运行机制的具体边界

### 4.1 Context、Memory 与 Skill

**历史与上下文分开**：Event Journal/Artifact Store 保存完整证据；Context 是每次请求的有界投影。折叠只改模型视图，不销毁原始 Trace。当前 `self.messages` 可演进为 LoopState 投影，不再兼任持久真相源。

默认 Context 策略依次采用：

1. **大结果引用化**：超过配置字节上限后保存到本 Run 的 Artifact Store，返回摘要、hash 和读取引用。不照搬原型写死的用户主目录。
2. **历史结果微压缩**：保留近期结果，旧结果缩略并保留调用 ID；仅清理可恢复正文。不得丢掉有未完成调用的半轮消息。
3. **结构化会话折叠**：汇总目标、约束、进度、证据引用和下一步；仅折叠闭合轮次。设置冷却、次数限制与失败回退，预留输出 Token 和工具 Schema 空间。阈值是基线参数，不是内核常数。

Memory Store 提供记录/索引，Memory Policy 决定抽取、去重、召回、冲突和遗忘；TTL、衰减、作用域分开配置。事实/偏好 Memory、可复用方法 Skill、当前任务 Context 有不同生命周期，不能都靠向 system prompt 追加文本实现。

Skill 机制解析元数据和资源引用，默认先暴露描述再按需加载正文。`scope/tier/version/provenance` 由目录与发布制品管理；匹配是可替换策略，Skill 文本不扩张权限。记忆、Skill 和外部文档保留来源及信任标签，注入指令区由明确策略决定。

### 4.2 工具、权限与 Host Envelope

工具定义包含名称、Schema、`owner`、`effects` 集合（`read/write/exec/network/message` 等）、资源范围、超时和幂等属性。一个工具可有多种 effects；缺元数据视为未知，需显式审查。`compact_context` 可能写制品和调用模型，不能只按名称标成 read。

工具执行链固定为：

```text
ToolCall → 工具选择/参数改写 → Schema 与最终资源解析
         → Host Envelope + 默认/论文权限策略 + 附加审查器
         → 合并裁决/必要审批 → 预算预留 → 执行后端
         → 原始回执与成本结算 → 结果投影 → 观察写回
```

权限分两层：

- **Host Envelope**：宿主签发的能力上限，含文件/网络/进程/消息目标范围、隔离后端与授权来源。不是论文槽位，不在候选可变字段中。子运行能力为父能力与任务授权交集。宿主可创建模拟环境对比不同权限策略，不能借此放宽真实宿主边界。
- **可替换权限策略**：`defaults/permission` 提供 `readonly/ask/auto` 基线；功能论文约束自身资源；安全论文可叠加审查或替换 `permission.policy`，始终保留宿主上限。权限覆盖消息发送和模型外发敏感数据等副作用。

裁决合并为 `DENY > ASK > ALLOW`，`ABSTAIN` 只是无意见。**只有存在覆盖最终工具、资源、参数的有效授权，且无拒绝/待审批项时才执行**；全弃权不允许。ASK 无处理器、超时或取消时不执行。审批 token 绑定 call ID、参数 hash、资源、策略 revision 和失效时间；参数变化重新裁决。Host 硬拒绝不能被策略 ALLOW 或确认按钮覆盖。

路径规范化、符号链接边界和执行能力由后端落实；Shell 黑名单仅是辅助检查，不能承担沙箱保证。同进程 Python 论文代码是可信代码：类型接口无法阻止直接文件/网络访问。生成工具、不可信候选代码需独立进程/沙箱，不挂载隐藏评测数据或宿主凭据。初期若仅有本地后端，必须如实报告隔离能力。

#### 4.2.1 默认权限解析、论文权限解析和安全论文分别放哪里

“解析”分两步：先解释工具参数对应的资源与副作用，再作权限裁决。默认工具的解释器放在默认 Tool Adapter 中；论文专属工具的解释器和语义检查放在该论文的入口类或包内，统一产出 `EffectRequest`。装配器注入真实 owner，Host 对最终路径/目标再校验，不能只相信论文自报 effects。

| 角色 | 放置位置 | 负责什么 | 是否能替换 |
| --- | --- | --- | --- |
| 默认权限解析/策略 | `defaults/permission.py` 与默认 Tool Adapter | 通用 read/write/exec/network 语义，readonly/ask/auto、默认工具参数范围 | permission.policy 可被安全实验显式替换 |
| 论文专属解析/策略 | `papers/<name>/extension.py`；变大后包内 `policy.py` | 自己的工具如何解析 memory ID/候选 ID；其资源范围、操作约束 | 随论文启停，普通 check_permission 按本论文 owner 派发，其余 ABSTAIN |
| 安全论文 | `papers/<security_name>/` 内 | 检测/限制其他工具或消息；可声明跨 owner 审查范围 | 可叠加 security.reviewers，或替换默认 permission.policy |
| 宿主上限与合并机制 | `runtime/host.py`、受控执行网关 | 真实执行能力、统一合并、审批绑定、强制后端边界 | 不由论文替换，不在候选进化范围 |

例如，记忆论文的 `memory_write(id, text)` 先解析为“写该论文 Memory Store 的记录”，自己的 `check_permission` 拒绝越界 ID；默认权限仍判断该次 write 是否获准。论文 ALLOW、默认 DENY 时最终拒绝；默认 ALLOW、论文 DENY 时同样拒绝。论文不相关的请求返回 ABSTAIN，不能把不认识的工具直接批准。

跨 owner 检查由显式注册的 security.reviewers 承担，清单需声明审查范围；普通论文的专属权限方法不会自动获得全局拦截职责。

安全研究有两种对照：**叠加防御**保留默认策略并新增审查器；**替换策略**只换 permission.policy，比较正常任务效用、攻击成功率和误拒率。若研究需要模拟更宽的权限，由宿主创建隔离实验环境并标入计划，真实宿主上限保持独立。

### 4.3 通讯机制、策略与传输

通讯包括 CLI/UI 输入、流事件、运行中 steer、审批响应、MCP 和父子 Agent；不等社区系统才预留接口。

| 层 | 最小契约 | 边界 |
| --- | --- | --- |
| 命令与消息 | `Envelope(id, kind, sender, recipient, run_id, correlation_id, reply_to, payload_ref, deadline, hop_limit)`；send/receive/ack | 区分普通数据、用户 steer、取消、审批；身份由宿主验证，payload 不能自封管理员 |
| 路由策略 | 目标选择、允许接收者、投递到 Context 的时机、委派/交接 | 在安全点消费，不直接改共享 messages，不默认复制全部历史 |
| 事件订阅 | 模型流、工具事件、权限等待、终态、cursor 订阅 | 观察流不能反向驱动工具；权威日志先持久化，再推送 UI |
| Transport | 本地队列起步，按需接 stdio/IPC/WebSocket/HTTP | 重连、鉴权、缓冲与背压属于适配器；MCP 是 Tool Adapter，不决定拓扑 |

消息需稳定 ID、去重、deadline、最大跳数和有界队列。第一版本地队列只承诺进程内投递；需要重启恢复时增加持久 Inbox/Outbox，明确至少一次投递并按 ID 去重，不宣称网络 exactly-once。跨 Agent 使用 `TaskContract(goal, acceptance, artifact_refs, budget_limit, permission_scope)`，转发不能提升权限。

团队编成、任务市场、声誉与社区治理留在 `multi-vk-agent-design.md` 的上层范围。本文件的 Runner、MessagePort、预算及链路 ID 是其基础契约；旧蓝图涉及底座接口时以本文为准，实现前需同步其接口名称。

### 4.4 预算、恢复与结果

BudgetLedger 统一计入主模型、折叠、检索模型、抽取、变异、Judge、重试和子运行成本。先预留，后凭 Usage/回执结算；缺 Usage 标记未知成本，不填 0。并发候选和子运行共享父预算上限。

持久化请求意图、call ID、工具版本、授权和执行回执。恢复时，读操作或幂等动作按协议重放；写操作结果未知则进入 `outcome_unknown` 并优先对账，禁止盲目重试。审批恢复检查 Spec、策略、参数和环境 revision。取消向子运行传播，已发生的副作用仍结算。每次模型调用或副作用执行前都重新检查取消和剩余预算，不能仅靠每轮 Loop 的 checkpoint。

同一 session 的写入以 revision/租约串行化，避免两个 Run 覆盖历史；共享 Memory/Skill 的变更使用版本检查。暂停时保存已执行及待执行的调用集合，恢复后不能重复已完成调用，也不能把未闭合的工具轮次送入下一次模型请求。

事件回放保证重建状态；录制模型/工具回执可用于离线行为回放。重新调用远程模型或真实环境是新测量，固定 seed 不等于确定性复现。

## 5. 五个 `*-proto` 的设计吸收清单

下表路径相对项目根目录，均为本次核查存在的源码入口。迁移以行为和契约为单位，不整体复制项目。

| 原型 | 参考源码入口 | 吸收设计与目标 | 不直接迁移的内容 |
| --- | --- | --- | --- |
| `pi-proto` | `pi-proto/packages/agent/src/agent-loop.ts`、`pi-proto/packages/agent/src/types.ts` | transformContext 与 convertToLlm 分离；工具前后处理、steer/follow-up、AbortSignal、事件接口 → Loop、Context/Model Adapter、MessagePort | TS 逐行翻译、TUI、整个 monorepo；其 Loop 不是本文行数模板 |
| `kitagent-proto` | `kitagent-proto/src/agent_runtime/core/engine/base.py`、`kitagent-proto/src/agent_runtime/core/sandbox/base.py`、`kitagent-proto/src/agent_runtime/core/permissions/policy.py`、`kitagent-proto/src/agent_runtime/core/events/bus.py` | Engine/Outcome/Suspension、沙箱生命周期与执行端口分离、保守权限、链路及事件序号 → Runner、Host/Tool Gateway、事件机制 | 部署系统和业务算子；权限正则不能当隔离保证 |
| `kitagent-proto`（通讯/恢复） | `kitagent-proto/src/agent_runtime/core/bus/envelope.py`、`kitagent-proto/src/agent_runtime/core/transport/ipc_broadcaster.py`、`kitagent-proto/src/agent_runtime/core/graph/recovery.py` | RPC/事件类型分离、session 归属、有限缓冲、恢复语义 → Command/Message Adapter、订阅和恢复机制 | TCP daemon 不是最小 Harness 前置依赖 |
| `vk-agent-proto`（上下文） | `vk-agent-proto/agents/result_storage.py`、`vk-agent-proto/agents/tool_results.py`、`vk-agent-proto/agents/session_memory.py`、`vk-agent-proto/agents/context_runtime.py`、`vk-agent-proto/agents/eval_folding.py` | 大结果持久化、保留调用配对的压缩、结构化折叠、paired 折叠实验 → Artifact Store、`defaults/context/`、实验配方 | 原型协议分支移到 llm 边界；不复制全局目录、Mixin、双份循环 |
| `vk-agent-proto`（学习/制品） | `vk-agent-proto/agents/online_skill_evolution.py`、`vk-agent-proto/agents/skill_candidates.py`、`vk-agent-proto/agents/skill_evolution.py`、`vk-agent-proto/agents/storage.py`、`vk-agent-proto/agents/subagent.py` | Extractor/Maintainer、add/merge/discard、base hash 与隔离候选、原子写/锁、子代理配置裁剪 → online_skill 包、候选 Store、Runner | 不把在线抽取绑定自动发布；不把供应商 transcript 处理扩散到论文代码 |
| `EvoHarness-proto`（搜索） | `EvoHarness-proto/agents/skill_search/controller.py`、`EvoHarness-proto/agents/skill_search/protocol.py`、`EvoHarness-proto/agents/skill_search/selection.py`、`EvoHarness-proto/agents/skill_search/certification.py` | 可恢复搜索、全成本预算、case score vector、可恢复 RNG、冠军/认证/采用分离、封存集尝试登记 → Controller、Evaluator、skill_search 包、发布门 | 其 case 领先覆盖前沿不是通用 Pareto 集；合成验证不当作真实收益 |
| `EvoHarness-proto`（治理原语） | `EvoHarness-proto/agents/skill_scope.py`、`EvoHarness-proto/agents/skill_tiers.py`、`EvoHarness-proto/agents/memory_lifecycle.py`、`EvoHarness-proto/agents/extraction_window.py`、`EvoHarness-proto/evoharness/work/handoffs.py`、`EvoHarness-proto/evoharness/governance/budget_gateway.py` | Skill scope/tier、记忆冲突/衰减、窗口 claim/完成、快照交接、预留结算 → 默认策略、学习协议、通讯与预算 | 企业组织、岗位、审批后台、飞书产品流；借鉴概念并重新验证边界 |
| `AgentPilot-proto`（策略/执行） | `AgentPilot-proto/agentpilot/src/agentpilot/policy/ucb/arm_allocator.py`、`AgentPilot-proto/agentpilot/src/agentpilot/policy/proposer/counterexample_review.py`、`AgentPilot-proto/agentpilot/src/agentpilot/realization/base.py` | 方向/生成容量分配、反例审查、提案与实现分离 → ucb_pilot 包、Proposal/Realization Adapter；不是 Loop 内工具调度器 | 不把完整多层搜索概括成一个普通 UCB 公式；不迁移多宿主 CLI |
| `AgentPilot-proto`（评测） | `AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py`、`AgentPilot-proto/agentpilot/src/agentpilot/evaluation/frozen_plan.py`、`AgentPilot-proto/agentpilot/src/agentpilot/evaluation/sealed/contracts.py`、`AgentPilot-proto/agentpilot/src/agentpilot/evaluation/sealed/service.py`、`AgentPilot-proto/agentpilot/src/agentpilot/evaluation/admission.py` | 冻结配对计划、有效性与装置故障分离、sealed 授权/尝试/结算、准入证据 → Evaluator、EvaluationPlan、Release Gate | 冻结文件不等于防泄漏；相同 seed 不等于无噪声 |

优先借鉴 pi 执行边界与 kitagent 公共端口，再拆 vk-agent 默认栈；具备独立评测后引入 EvoHarness/AgentPilot 改进策略。原型中的全局缓存、目录常量、组织模型和框架依赖需重新审视。

## 6. 通用 RSI 外循环与实验接口

### 6.1 什么可以递归改进

第一版支持配置/文本制品：Prompt、Skill、Context/Memory Policy 参数、工具可见集合、模型路由和拓扑。下一阶段支持新工具及策略代码：候选携带代码/依赖制品，隔离构建执行，经相同评测和采用门生效。权重训练通过外部训练 Adapter 产出权重引用，不塞进 Harness。

搜索对象不能局限于 Skill：已采用 Agent 在后续代继续提案，也可在白名单内改进 proposer/selector 等学习策略。`ExperimentSpec.mutable_paths` 声明可改字段和制品，超范围拒绝。改变学习策略时使用固定、外部的元评测协议；评分规则、隐藏数据、宿主权限、发布授权不在搜索空间中。

### 6.2 候选生命周期

```text
执行/反馈 → Observation → Proposal → staged Candidate
         → validate/build → isolated evaluation → selection
         → locked finalist → certification → adopted version
         → 后续任务产生新证据 → 下一代 Proposal
```

Controller 负责阶段执行、持久化和预算；论文策略决定提案、父代采样、变异、预算分配与选择。不同外循环可实现 EvolutionRunner，但仍通过受控服务评测、存候选、申请采用，不能在自己的 evolve 中任意覆盖活动目录。

状态至少区分 `staged/validated/evaluated/selected/certified/adopted/rejected/rolled_back` 并保存转移回执。冠军不等于认证，通过认证不等于采用。发布用 expected active hash 做 CAS，原子切换制品清单，保留旧版本；多文件不能只备份一份 SKILL.md。回滚产生新采用记录，不抹除证据。

在线学习默认任务后暂存候选；只有显式协议允许时才在任务间按门禁采用。离线冻结评测禁止跨 case 写回；持续学习实验按固定任务顺序、明确学习边界和逐 episode 快照评估，并报告适应成本。

### 6.3 Evaluator：先保证证据，再讨论效果

- **数据用途分开**：search/train 提供反馈；validation 用于选型；sealed/test 仅用于协议允许的认证。Optimizer 接收受限 SearchEvidence，不见封存样本、答案和逐例泄漏反馈。候选 Runner 仅获当前任务输入，评分在外部完成。
- **冻结计划**：锁定 case、初始环境、模型参数、指标/方向、重试规则、预算口径、重复次数、配对顺序、准入阈值。双方从独立的相同快照运行，必要时随机化/交错执行以减小环境漂移。
- **公平消融**：测 Context 只替换 context.policy，其余绑定相同；不能 bare vs default 同时改多个维度后归因于折叠。另提供 bare、baseline、单模块与组合的因子实验。
- **细粒度证据**：保存 case/replicate score vector、失败、决策、有效样本量、缺测和装置故障；不把缺测默认为 Agent 得 0，也不静默丢掉坏样本。
- **成本和统计**：报告质量、Token、总预算、延迟、安全指标。计划声明指标方向、置信区间方法、最小有效样本量。seed 仅辅助定位，不保证远程采样一致。Pareto 维度与选择规则由论文定义。
- **密封不是目录名**：同进程可信开发模式仅提供流程约束；严格 sealed 需独立评测进程/服务与访问隔离。登记可见查询和失败尝试，按协议耗额度或退役污染集；不能反复依据 test 调参后仍声称独立测试。

FakeLLM/录制回执验证装配、状态机、约束和协议；真实模型效果通过独立实验取得。单测不能要求“搜索两轮必优于基线”，允许无显著提升或无候选通过，保留负结果。

### 6.4 前沿论文的实验修改面

| 方向 | 替换/新增的面 | 必须记录的实验信息 |
| --- | --- | --- |
| 在线经验/Skill 进化 | learning.policy、可选 skill.policy | 反馈窗口、提案依据、使用统计、采用时点/版本 |
| 新型 Memory/Context | memory.policy/store、context.policy | 召回证据、摘要来源、历史保留规则、额外模型成本 |
| Prompt 反思/进化 | EvolutionPolicy、Prompt 制品、组件反馈 Adapter | 逐例表现、反思 Trace、选择与合并谱系 |
| 图拓扑/规划/搜索 | Runner、模型/工具选择、MessageRoutePolicy | 节点/边、分支/回溯、预算、父子 Trace；节点可为工具或计算操作 |
| 生成工具/代码 Agent | Realization Adapter、隔离 Runner、工具提供者 | 代码/依赖 hash、构建诊断、权限请求、基线对照 |
| 安全/信息流 | 权限策略、信任标签、必要的专用 Runner | 控制/数据流、来源、泄露/越权、正常任务效用和攻击样本版本 |
| 学习策略自改进 | proposer/selector 制品、外部 meta EvaluationPlan | 可改字段、代际边界、总搜索成本、固定外部指标 |

下列是论文接口适配建议，不是复现完成声明：

- **GEPA**：从轨迹反思修改 Prompt，结合候选前沿的互补经验，因此要保留组件 Prompt、逐例表现和合并谱系。Harness 的“质量—成本”多指标可用于扩展实验，但二维 Pareto 单测不能直接称为 GEPA 复现。[论文](https://arxiv.org/abs/2507.19457)
- **GPTSwarm**：计算节点与信息流边组成图，并优化节点 Prompt 和连接；需 Runner/图制品接口，不能仅改 before_llm。[论文](https://proceedings.mlr.press/v235/zhuge24a.html)
- **CaMeL**：从可信请求分离控制/数据流，在工具边界用 capability 约束数据流；需专用 Runner、来源标签及权限机制，不能简化成 after_tool 文本净化器。[论文](https://arxiv.org/abs/2503.18813)

每篇论文包记录论文/代码版本、目标假设、方法到端口的映射、与原文的差异、可改字段、baseline、数据划分/污染规则、消融矩阵、运行命令、预算和负结果。新增论文先核对原文，不按简称推测算法。

例如，只研究 Context 时，实验描述至少包含以下字段。此为配置形状示意，引用为占位符，不是已实现的 CLI 格式；resolved baseline 中的其余绑定保持一致：

```yaml
id: context-fold-ablation
baseline_spec_ref: "artifact:<locked-baseline-hash>"
mutable_paths: ["bindings.context.policy"]
variants:
  - {id: raw, context_policy: "context.raw"}
  - {id: micro, context_policy: "context.micro"}
  - {id: fold, context_policy: "context.structured_fold"}
learning_mode: frozen
state_reset: per_case_snapshot
evaluation_plan_ref: "plan:<frozen-plan-id>"
replicates: 3
budget: {max_total_tokens: 100000, includes_auxiliary_calls: true}
metrics:
  task_success: {direction: maximize}
  total_tokens: {direction: minimize}
```

Controller 只获允许公开的计划元数据；隐藏数据与最终评分凭据由 Evaluator 独立持有。切换到持续学习实验时，必须同时改变学习模式和评测协议，不能暗中解除 state reset。

## 7. 目标目录与渐进开发路线

### 7.1 目录按公共机制与论文交付组织

```text
vk-agent/
├── loop.py                   # 仅依赖 LoopState、RunPorts、结果契约
├── models.py                 # 小型公共数据契约，过大时按领域拆分
├── llm.py                    # 模型协议边界，流/多模态按需演进
├── tools.py                  # 描述、Registry；执行交给 Gateway
├── harness.py                # Spec、Manifest 解析及依赖装配
├── main.py                   # CLI，不负责进化算法内部步骤
├── evaluator.py              # 评测入口，复杂时拆 evaluation/
├── runtime/
│   ├── ports.py              # 小型机制/策略 Protocol、契约版本
│   ├── runner.py             # 默认 Loop Runner、Run 生命周期
│   ├── gateways.py           # 模型、工具、副作用执行管道
│   ├── host.py               # 宿主能力/隔离接口，不在搜索空间
│   ├── events.py             # 顺序、投影、观察者
│   ├── storage.py            # 原子写、锁、Artifact Store
│   ├── candidates.py         # 候选、快照、CAS 采用与回滚
│   ├── budget.py             # 预留、结算、父子预算
│   ├── messaging.py          # Envelope、队列、去重、安全点投递
│   └── recovery.py           # 意图/回执对账、审批恢复
├── defaults/
│   ├── context/              # 三层折叠参考策略
│   ├── memory.py             # 文件 Store + Memory Policy
│   ├── skill.py              # SKILL.md 机制 + Skill Policy
│   ├── permission.py         # 可替换基线，不是 Host Envelope
│   └── routing.py            # 默认模型/工具/消息选择，按需拆分
├── evolution/
│   ├── controller.py         # 外循环通用阶段与恢复
│   └── contracts.py          # Proposal、SearchView、Selection
├── papers/
│   ├── reflexion.py           # 轻量实验：单文件入口类
│   └── <paper_name>/
│       ├── __init__.py       # 导出唯一入口类
│       ├── extension.py      # 从一个类开始；算法/工具/权限集中于此
│       ├── README.md         # 原文映射、差异、复现记录
│       ├── manifest.json     # 可选：版本、端口、依赖、参数 Schema
│       ├── configs/          # 按需：baseline、论文版本、消融配置
│       └── tests/            # 按需：算法与端口契约
├── experiments/              # 冻结计划/数据引用，无密钥或受限数据
├── tests/                    # 核心、默认实现、集成验证
└── .vk-agent/                # 运行数据，目录可注入，通常不入版本库
    ├── artifacts/            # 不可变 Prompt/Skill/代码/原始结果
    ├── runs/<run_id>/        # Manifest、事件、回执
    ├── state/<namespace>/    # 有意共享的记忆/学习状态
    └── searches/<search_id>/ # 候选池、评测证据、谱系
```

目录是职责地图，不要求先建空文件。接口可先集中少量定义，出现第二实现或复杂职责后再拆。公共机制不复制到每篇论文；默认机制也无特殊装配后门。

### 7.2 学习路线：83 个小步骤，逐步赋能

**一次只实现一行，不以完成一个 Phase 为一次任务**。P0 是现有代码复习，P1—P8 为主线，P9 是按兴趣选修的研究入口。P9 的论文算法还需结合原文继续拆分，不能把一个研究方向当作一次开发。

每行给出本次行为、目标文件、参考源码中的符号和验收。通常只改一个核心文件，必要时加一份针对新行为的测试；不是先建完目录、再一次填满。新文件/SDK API 是目标设计，参考源码只借鉴相应行为，不逐行复制其框架。默认模块也从一个类起步。

每次学习按四步进行：**读指定符号及其直接依赖 → 用几句话解释输入/输出 → 只实现本行行为 → 用 FakeLLM/FakeTool/临时目录观察结果**。有状态机、权限、协议或隔离约束时写有意义的测试；纯文档/元数据修改只做相应检查，不凑测试数量。学习时可在每行后停下来复述或手改，实际开发以你当次指定的范围为准；实际提交 Git 仍由你决定。

前置顺序是 P0→P1→P2→P3→P4→P5→P6→P7→P8。P6 之后已有可用实验底座，可跳到需要的 P9 分支；要做多代离线搜索再走 P8。P3 只做最小预算，P8 才扩展持久预留与恢复；不要提前一次做完整账本。P0 已有的基础行为不重复实现，其余步骤均不因写在本文中就标为完成。

#### 7.2.1 P0：复习现有裸 Agent（4 步）

**本阶段学什么**：只理解已有模型—工具闭环，不重写已完成代码。以下是复习节点，不是新功能承诺。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P0.1 协议中立数据 | 阅读 models.py，手工构造 Message、ToolCall、LLMResponse。 | [models.py](models.py) → `ToolCall` | 不引入框架；能解释工具结果为何必须带 call ID。 |
| P0.2 直接回答 | 只跟读 loop.py 中无工具调用的分支。 | [loop.py](loop.py) → `Agent.run` | 用 FakeLLM 返回一句话，只发生一次模型调用。 |
| P0.3 工具调用与观察回写 | 阅读 tools.py 的 Registry，再跟读 loop.py 的工具分支。 | [tools.py](tools.py) → `ToolRegistry.execute` | 手写两轮调用，解释结果如何成为下一轮输入；未知工具回传错误。 |
| P0.4 模型边界与结束条件 | 阅读 llm.py 协议适配、loop.py 的 max_turns，再运行现有六项测试。 | [llm.py](llm.py) → `to_anthropic_messages` | 双协议配对合法；超过轮数明确失败；不新增记忆、Skill 或权限逻辑。 |

**阶段检查点**：能够手画一次“用户输入→模型请求→工具结果→最终回答”的消息序列。

#### 7.2.2 P1：一次只学一个赋能动作（9 步）

**本阶段学什么**：先显式挂一个类，再做默认组合；本阶段只用 FakeLLM/FakeTool，不实现自动发现或全部机制。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P1.1 端口适配，行为不变（已完成，2026-12-06） | runtime/ports.py 定义最少的 infer/execute 接口；在 loop.py 外适配现有 LLM/Registry。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `AgentLoopConfig` | FakeLLM 的输入、输出与原 Loop 相同；暂不接 Hook 和存储。已通过原 6 项测试与新增 7 项端口契约测试。 |
| P1.2 外层 Wrapper（已完成，2026-12-06） | runtime/runner.py 的 DefaultRunner 只委托原 Agent.run()，CLI 使用 Runner。 | [kitagent-proto/src/agent_runtime/core/engine/base.py](kitagent-proto/src/agent_runtime/core/engine/base.py) → `ExecutionEngine` | 直接与包装路径的回答、模型请求、历史、工具和回调一致；异常与轮数上限保持原样。已通过全部 16 项离线测试（新增 3 项）。 |
| P1.3 第一个空扩展类（已完成，2026-12-06） | harness.py 定义轻量 Extension 与显式 use(Class)，按类逐次构造实例，成功后派发只读 after_run 事件；不做 registry。 | [pi-proto/packages/coding-agent/src/core/extensions/types.ts](pi-proto/packages/coding-agent/src/core/extensions/types.ts) → `ExtensionFactory` | EchoExtension 每个成功任务仅通知一次且不改变回答；类入口先支持 id/hooks，完整 §3.5 契约待后续实现。已通过全部 22 项离线测试（新增 6 项）。 |
| P1.4 一个 Context 接口（已完成，2026-12-06） | ports.py 增加 ModelRequest/ContextPolicy；context.py 默认透传并装饰模型端口，Harness 接入 build_request 与 unuse。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `transformContext` | 提示每次推理可见，卸载后不再注入；Loop 无修改，原历史/Schema 不被编辑。已通过全部 29 项离线测试（新增 7 项），含异常及取消端口恢复。 |
| P1.5 局部 replace（已完成，2026-12-06） | harness.py 实现仅 context.policy 的绑定表；provides/replaces 声明与 async build 契约校验，候选配置通过后更新。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `AgentLoopConfig` | A 的 build 被 B 替换，普通第二提供者报错；卸载恢复前者或默认策略，原 Hook 保留。全部 37 项离线测试通过（新增 8 项）。 |
| P1.6 默认能力组合（已完成，2026-12-07） | defaults/ 的 DefaultPrompt 固定渲染已有指令，DefaultContext 透传；Harness.default(agent) 只装配类，bare 不装默认组件。 | [pi-proto/packages/coding-agent/src/core/system-prompt.ts](pi-proto/packages/coding-agent/src/core/system-prompt.ts) → `buildSystemPromptSections`；此步只取最小固定片段 | 替换 Context 后 Prompt 保留且先执行；卸载恢复默认 Context。bare 保留原 Agent 依赖，45 项离线测试通过（新增 8 项）；未实现全部默认能力。 |
| P1.7 新增能力与多接口单类（已完成，2026-12-07） | provides/replaces 支持四个已知接口；单类按本次运行创建一次实例，分别接到请求、选择和提案消费阶段。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `AgentLoopConfig` | 新增学习保留 Skill；同实例多端口/Hook，未知必要端口报缺少 consumer/契约。最小选择/提案均被实际调用，56 项离线测试通过（新增 11 项），无落盘发布。 |
| P1.8 生命周期与归属（已完成，2026-12-07） | Harness.build/close 与单次 HarnessRun；默认/论文 tools() 和 Hook 按 owner 登记，关闭释放资源。 | [pi-proto/packages/coding-agent/src/core/extensions/types.ts](pi-proto/packages/coding-agent/src/core/extensions/types.ts) → `ToolDefinition`；[tools.py](tools.py) → `ToolRegistry` | 卸载后下一 Run 无残留，活动快照固定；同名工具报错，私有实例/handler 隔离，失败/取消清理。68 项离线测试通过（新增 12 项）。 |
| P1.9 冲突与组合解释（已完成，2026-12-07） | harness.py 组织解析，runtime/assembly.py 稳定依赖排序、原子多端口校验和 explain_bindings；结构化错误。 | [kitagent-proto/src/agent_runtime/core/engine/base.py](kitagent-proto/src/agent_runtime/core/engine/base.py) → `EngineErrorDetail` | 最终提供者/版本/替换链可打印；循环、缺失依赖、半替换报错，显式拆分可组合；80 项离线测试通过（新增 12 项），无运行中热重载。 |

**阶段检查点**：一个论文类只替换一个端口，其他默认能力不变，Agent 源码不出现论文名称。

#### 7.2.3 P2：默认与论文权限分开实现（9 步）

**本阶段学什么**：只扩展工具执行端口，先学参数解释，再学权限合并；不一次完成整个安全系统。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P2.1 工具 effects/owner（已完成，2026-12-08） | tools.py 的 Tool 增加 effects 与资源解析器字段，保留装配 owner；诊断与快照透传，未知值显式保留。 | [kitagent-proto/src/agent_runtime/core/tools/base.py](kitagent-proto/src/agent_runtime/core/tools/base.py) → `BaseTool`（借鉴描述/执行分离，字段为本项目设计） | write 与 network 可同时声明；未知与空集合不同，解析器仅保存不隐式调用。89 项离线测试通过（新增 9 项），未提前实现资源规范化或权限阻断。 |
| P2.2 Schema 校验（已完成，2026-12-08） | runtime/gateways.py 校验工具入参，Registry/适配器/运行工具视图在实际执行前接入。 | [kitagent-proto/src/agent_runtime/core/tools/invocation.py](kitagent-proto/src/agent_runtime/core/tools/invocation.py) → `invoke_tool` 的 model_validate/schema_error 分支 | 无效参数不进 handler；错误包含 call ID，模型修正可继续。Draft 2020-12、无类型强转/外部检索，临时依赖环境全部 100 项离线测试通过（新增 11 项），不复制恢复和重试。 |
| P2.3 标准 EffectRequest（已完成，2026-12-09） | runtime/ports.py 定义冻结请求；defaults/tools.py 的 FileToolAdapter 归一文件资源，Registry/适配器接入 Schema 后解析。 | [kitagent-proto/src/agent_runtime/core/sandbox/base.py](kitagent-proto/src/agent_runtime/core/sandbox/base.py) → `SandboxRuntime.read_text/write_text`；[sandbox/models.py](kitagent-proto/src/agent_runtime/core/sandbox/models.py) → `ReadRequest/WriteRequest` | 同一路径不同表示得到同一 file URI；解析失败不执行，未知与空资源区分。116 项离线测试通过（新增 16 项），临时目录实际读写；未加权限/审批/沙箱，base_path 不是访问上限。 |
| P2.4 默认权限基线（已完成，2026-12-09） | runtime/ports.py 增加裁决/策略契约；defaults/permission.py 独立实现 readonly/ask/auto、未知规则与精确授权。 | [kitagent policy](kitagent-proto/src/agent_runtime/core/permissions/policy.py) → PermissionDecision/evaluate；[strict settings](claude-code-proto/examples/settings/settings-strict.json) → ask/deny | readonly 拒绝写/exec/网络/消息；未知不自动允许；auto 精确覆盖 owner、工具与全部效果/资源。135 项离线测试通过（新增 19 项），不连接执行、审批或 Host。 |
| P2.5 论文专属解释/权限 | 在测试论文类中写专属工具参数解释与 check_permission，限定其候选区。 | [vk-agent-proto/agents/skill_candidates.py](vk-agent-proto/agents/skill_candidates.py) → `_validate_candidate` | 本论文越界 ID 被拒；无关 owner 返回 ABSTAIN；默认解析器不认识论文业务也可运行。 |
| P2.6 统一裁决合并 | runtime/gateways.py 接默认/论文策略，加入 DENY/ASK/ALLOW/ABSTAIN 合并。 | [kitagent-proto/src/agent_runtime/core/permissions/policy.py](kitagent-proto/src/agent_runtime/core/permissions/policy.py) → `PermissionDecision` | 论文 ALLOW+默认 DENY 仍拒绝；全弃权不执行；本步不写 UI。 |
| P2.7 最小审批回调 | 注入 approve(request) 回调，绑定最终参数 hash；先用 FakeApproval。 | [kitagent-proto/src/agent_runtime/core/permissions/manager.py](kitagent-proto/src/agent_runtime/core/permissions/manager.py) → `PermissionManager` | 同意才执行；拒绝、超时、参数变更都不能沿用旧许可。 |
| P2.8 Host 与执行后端 | runtime/host.py 实现本地实验能力范围；Gateway 在实际执行前强制检查。 | [kitagent-proto/src/agent_runtime/core/sandbox/base.py](kitagent-proto/src/agent_runtime/core/sandbox/base.py) → `SandboxBackend` | 策略全部 ALLOW 也无法突破宿主授权；如实标记本地后端不是不可信代码沙箱。 |
| P2.9 安全论文两种装法 | 写一个小测试扩展：先追加 reviewer，再显式替换 permission.policy。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `beforeToolCall` | 两种实验都保留 Host；论文工具改参后重新校验和裁决，不绕路执行。 |

**阶段检查点**：默认权限和论文自有权限都能独立生效，任一拒绝都不能执行。

#### 7.2.4 P3：运行证据与隔离（6 步）

**本阶段学什么**：先保存少量结构化事件，再固定配置和预算；复杂恢复仍留到后续。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P3.1 原子写 | runtime/storage.py 只实现 atomic_write_text；目标目录通过参数传入。 | [vk-agent-proto/agents/storage.py](vk-agent-proto/agents/storage.py) → `atomic_write_text` | 写失败不留下半个正式文件；不接候选发布。 |
| P3.2 追加事件 | runtime/events.py 定义 Event、单 Run seq，再用 JSONL 记录。 | [kitagent-proto/src/agent_runtime/core/events/bus.py](kitagent-proto/src/agent_runtime/core/events/bus.py) → `EventBus` | 事件顺序可核对；trace 观察者不改模型请求。 |
| P3.3 终态与清理 | runtime/runner.py 区分正常、失败、取消，finally 关闭运行资源。 | [kitagent-proto/src/agent_runtime/core/engine/base.py](kitagent-proto/src/agent_runtime/core/engine/base.py) → `RunOutcome` | 工具/模型异常也有终态和清理；可选 UI 观察者失败不改回答。 |
| P3.4 纯数据 AgentSpec | models.py 增加最少 Spec 字段与 JSON 往返，暂不增加搜索算法。 | [models.py](models.py) → `Message` | Prompt、绑定和制品引用能往返；不序列化 Python 实例或密钥。 |
| P3.5 锁定运行配置与状态 | harness.py 构建 ResolvedSpec，runtime/runner.py 注入 run/state 目录。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/frozen_plan.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/frozen_plan.py) → `FrozenActionEvaluationPlan` | 活动 Run 不受外部配置修改影响；两 Run 的私有目录和实例隔离。 |
| P3.6 最小预算网关 | runtime/budget.py 先做单运行预算检查；模型、侧向调用与工具统一记 Usage。 | [EvoHarness-proto/evoharness/governance/budget_gateway.py](EvoHarness-proto/evoharness/governance/budget_gateway.py) → `require_record` | 折叠/抽取将来不能免费调用；未知 Usage 不记 0，取消在每次调用前检查。 |

**阶段检查点**：能解释一条回答来自哪份配置、哪些调用；异常和取消也有可用证据。

#### 7.2.5 P4：上下文折叠拆成八次学习（8 步）

**本阶段学什么**：每一步只改变模型视图；不删除原始事件，也不一次迁移 ContextRuntime。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P4.1 历史与投影分离 | defaults/context/extension.py 先实现 raw projection，不做压缩。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `convertToLlm` | 同一原始历史可生成两种请求视图；协议转换仍只在 llm.py。 |
| P4.2 ArtifactRef | runtime/storage.py 增加大结果保存/读取，models.py 增加引用类型。 | [vk-agent-proto/agents/result_storage.py](vk-agent-proto/agents/result_storage.py) → `persist_tool_result` | 保存后按 hash 校验原文；目录可注入；本步不自动截断消息。 |
| P4.3 结果过大时引用化 | defaults/context/result_store.py 在 after_effect 返回有界预览与引用。 | [vk-agent-proto/agents/result_storage.py](vk-agent-proto/agents/result_storage.py) → `persist_tool_result` | 50KB 输出完整可读，模型只见预览；权限/审计仍引用原始回执。 |
| P4.4 旧工具结果微压缩 | defaults/context/micro_compact.py 只缩短旧结果，保留近期 K 条。 | [vk-agent-proto/agents/tool_results.py](vk-agent-proto/agents/tool_results.py) → `compact_tool_results` | 压缩后工具调用配对合法；原始事件未变；只清理可恢复正文。 |
| P4.5 结构化摘要格式 | defaults/context/session_fold.py 先写摘要 Schema 与解析器。 | [vk-agent-proto/agents/session_memory.py](vk-agent-proto/agents/session_memory.py) → `parse_folded_memory` | 手工 JSON 合法/缺字段/截断三种输入行为清楚；先不调用模型。 |
| P4.6 一次侧向摘要调用 | session_fold.py 用受控模型网关生成一次摘要，不自动触发。 | [vk-agent-proto/agents/session_memory.py](vk-agent-proto/agents/session_memory.py) → `build_folding_user_prompt` | FakeLLM 返回摘要后仅替换闭合前缀；Token/失败被记录。 |
| P4.7 自动与主动触发 | extension.py 加阈值触发和 compact_context 工具，共用 fold 服务。 | [vk-agent-proto/agents/context_runtime.py](vk-agent-proto/agents/context_runtime.py) → `ContextRuntime` | 两种触发得到相同折叠契约；工具如实声明写制品/调用模型的 effects。 |
| P4.8 冷却、回退与上下文预算 | extension.py 加 cooldown/max_folds，计算 Schema/输出预留预算。 | [vk-agent-proto/agents/context_runtime.py](vk-agent-proto/agents/context_runtime.py) → `ContextRuntime` | 摘要失败回到已声明路径，不循环折叠；更换 ContextPolicy 不改 Loop。 |

**阶段检查点**：能单独关闭每层折叠，解释其输入、输出、触发规则与额外成本。

#### 7.2.6 P5：Memory 和 Skill 分开、逐步赋能（11 步）

**本阶段学什么**：先实现可读写的机制，再加一个最简单策略；论文后续只替换自己研究的部分。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P5.1 MemoryRecord 与文件格式 | defaults/memory.py 只定义记录、frontmatter 与目录参数。 | [vk-agent-proto/agents/memory.py](vk-agent-proto/agents/memory.py) → `MemoryEntry` | 一条记录可往返，项目事实与方法型 Skill 不混存。 |
| P5.2 Memory Store 读写 | memory.py 实现 list/save/delete，通过受控工具服务访问。 | [vk-agent-proto/agents/memory.py](vk-agent-proto/agents/memory.py) → `save_memory` | 跨两次实例可持久化；删除越界文件被拒；先不召回。 |
| P5.3 默认召回策略 | memory.py 添加有限条数的关键词召回，输出 ContextContribution。 | [vk-agent-proto/agents/memory.py](vk-agent-proto/agents/memory.py) → `select_relevant_memories` | 命中与不命中可解释；不直接拼接 Agent.messages。 |
| P5.4 召回预算与去重 | memory.py 给召回设置数量/字数上限、同轮去重与超时回退。 | [vk-agent-proto/agents/memory.py](vk-agent-proto/agents/memory.py) → `select_relevant_memories` | 同一记录不重复注入；没召回结果或超时时不无限阻塞主任务。 |
| P5.5 Memory 冲突处理 | memory.py 在相同主题的多条记录中标记冲突和来源，不静默覆盖。 | [EvoHarness-proto/agents/memory_lifecycle.py](EvoHarness-proto/agents/memory_lifecycle.py) → `resolve_conflicts` | 新旧冲突记录可追溯，未配置冲突策略时明确报告而非自动编造结论。 |
| P5.6 遗忘/衰减策略 | memory.py 再单独增加按时钟与 TTL/衰减参数的召回权重策略。 | [EvoHarness-proto/agents/memory_lifecycle.py](EvoHarness-proto/agents/memory_lifecycle.py) → `recall_weight` | 固定时钟下过期或低权重记录处理可解释；不因降低权重删除原始证据。 |
| P5.7 Skill 文件解析 | defaults/skill.py 只解析 SKILL.md 的元数据和正文。 | [vk-agent-proto/agents/frontmatter.py](vk-agent-proto/agents/frontmatter.py) → `parse_frontmatter` | 合法与坏文件分开处理；暂不让模型自动选 Skill。 |
| P5.8 Skill Catalog | skill.py 建可注入目录的 discover/read，生成稳定引用。 | [vk-agent-proto/agents/skills.py](vk-agent-proto/agents/skills.py) → `discover_skills` | 两个目录同名冲突明确；正文与资源按版本读取，不复制进论文包。 |
| P5.9 按需加载工具 | skill.py 注册 use_skill，先只暴露说明，调用后加载正文。 | [vk-agent-proto/agents/skills.py](vk-agent-proto/agents/skills.py) → `execute_skill` | 正文未选择时不注入；选择后交 Context 消费；工具仍走权限。 |
| P5.10 最小 SkillPolicy | skill.py 加关键词 select；接口与 Catalog 读取机制分开。 | [vk-agent-proto/agents/skills.py](vk-agent-proto/agents/skills.py) → `build_skill_descriptions` | 一个测试论文类替换 select，默认 Catalog、Context、Memory 不变。 |
| P5.11 Skill 作用域 | skill.py 加 scope 校验；tier 先保留字段，晋级放进发布协议。 | [EvoHarness-proto/agents/skill_scope.py](EvoHarness-proto/agents/skill_scope.py) → `scope_mismatch` | 项目 A 的 Skill 不因同名被项目 B 读取；本步不实现自动进化。 |

**阶段检查点**：默认 Memory/Skill 可用，且替换策略不要求重写存储或复制到论文目录。

#### 7.2.7 P6：先有评测和候选，再自进化（9 步）

**本阶段学什么**：先跑一个固定任务，再做配对与候选发布；不能一上来照搬完整 paired.py。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P6.1 一个 case 的评分 | evaluator.py 定义输入/期望/评分函数，先用确定性题目。 | [vk-agent-proto/agents/eval_folding.py](vk-agent-proto/agents/eval_folding.py) → `score_answer` | 答对、答错、未测分别记录；评分函数不交给候选修改。 |
| P6.2 单份配置评测 | evaluator.py 用 FakeLLM 跑基线并保存 case 证据。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py) → `CellMeasurement` | 结果绑定 Spec 和制品 hash；不能只保存总分。 |
| P6.3 同题配对 | evaluator.py 从相同初始快照分别运行基线/候选。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py) → `EvaluationCell` | 只换 Context 的实验其余绑定相同；内存和文件写回不跨候选共享。 |
| P6.4 冻结计划 | models.py/evaluator.py 固定 case、重复次数、模型设置和重试规则。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py) → `FrozenPairedPlan` | 运行中改计划或制品会被识别；seed 不冒充确定性。 |
| P6.5 多维结果与有效性 | evaluator.py 增加 case vector、Token/延迟及装置故障状态。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/paired.py) → `MeasurementStatus` | 缺测不默认为 0；报出有效样本量；本步不强行上复杂统计。 |
| P6.6 隔离候选 stage/diff | runtime/candidates.py 只实现暂存与 diff；记 base hash。 | [vk-agent-proto/agents/skill_candidates.py](vk-agent-proto/agents/skill_candidates.py) → `stage_candidate` | 生成候选不改活动 Skill，修改前后的内容可核对。 |
| P6.7 认证结论 | evaluator.py 用预先声明阈值产出 Evidence；候选状态记为 certified 或 rejected。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/admission.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/admission.py) → `decide_admission` | 没有提升或证据不足时不晋级；认证本身不发布。 |
| P6.8 原子采用与 CAS | candidates.py 添加 adopt，校验评测 hash 和当前 base。 | [vk-agent-proto/agents/skill_candidates.py](vk-agent-proto/agents/skill_candidates.py) → `apply_candidate` | 过期 base 拒绝；一次切换整份制品清单，下一 Run 读新版本。 |
| P6.9 快照回滚 | candidates.py 添加 rollback，保留采用历史和证据。 | [vk-agent-proto/agents/skill_candidates.py](vk-agent-proto/agents/skill_candidates.py) → `rollback_skill` | 采用→新任务→回滚后恢复旧制品；不删除失败候选。 |

**阶段检查点**：能从同初始状态比较两份配置，并证明“评过的制品就是采用的制品”。

#### 7.2.8 P7：第一篇论文，只写一个类起步（8 步）

**本阶段学什么**：建立 papers/online_skill/，算法仍集中在一个入口类；每次只添一个方法或一条状态转移。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P7.1 最小论文包 | papers/online_skill/ 先只建 __init__.py、extension.py、README.md。 | [vk-agent-proto/agents/online_skill_evolution.py](vk-agent-proto/agents/online_skill_evolution.py) → `OnlineSkillCandidate` | 类声明替换/新增面；explain_bindings 显示其余仍为默认；无强制 tools.py。 |
| P7.2 反馈窗口 | 给同一类增加窗口记录，先手工传用户纠偏与 Trace 引用。 | [EvoHarness-proto/agents/extraction_window.py](EvoHarness-proto/agents/extraction_window.py) → `save_pending_window` | 任务事实不误当技能；窗口有稳定 ID，不急着自动抽取。 |
| P7.3 Extractor | 入口类新增提案方法，通过模型网关抽一条结构化 Skill 候选。 | [vk-agent-proto/agents/online_skill_evolution.py](vk-agent-proto/agents/online_skill_evolution.py) → `extract_online_skill_candidate` | FakeLLM 的空/有效/无效 JSON 分别处理，不写线上目录。 |
| P7.4 Maintainer | 同一类新增 add/merge/discard 决策，先只打印结构化结果。 | [vk-agent-proto/agents/online_skill_evolution.py](vk-agent-proto/agents/online_skill_evolution.py) → `maintain_online_skill_candidate` | 三条分支清楚；合并指定基于哪个旧版本，暂不发布。 |
| P7.5 暂存及学习调用入口 | 将学习端口或 after_run 二选一接到 stage 服务，做窗口 claim/完成。 | [EvoHarness-proto/agents/extraction_window.py](EvoHarness-proto/agents/extraction_window.py) → `claim_window` | 同一窗口重放不重复提案；discard 不生成候选，add/merge 只暂存。 |
| P7.6 评测后下一 Run 生效 | 复用 P6 的评测/认证/采用服务，不给论文另写发布入口。 | [EvoHarness-proto/agents/skill_search/certification.py](EvoHarness-proto/agents/skill_search/certification.py) → `adopt_certified_candidate` | 正在运行的 Agent 不读半成品；未认证候选不成为默认 Skill。 |
| P7.7 来源与使用统计 | 入口类依次记 provenance、retrieved/used 等事实，算法按需再拆包内文件。 | [vk-agent-proto/agents/skill_evolution.py](vk-agent-proto/agents/skill_evolution.py) → `record_online_skill_provenance` | 每条候选可追溯窗口和 Trace；用两次运行检查统计，不靠助手自评当效果。 |
| P7.8 论文专用工具与权限练习 | 同一类加一个候选查询工具及 check_permission，再做卸载。 | [vk-agent-proto/agents/skill_candidates.py](vk-agent-proto/agents/skill_candidates.py) → `read_candidate` | 默认解析不必认识该工具；论文规则限制自身资源；卸载后工具与 Hook 均消失。 |

**阶段检查点**：能够指出该论文只改哪些端口，并独立关闭它、回到默认 baseline。

#### 7.2.9 P8：离线 RSI 也按小步展开（8 步）

**本阶段学什么**：先做一代最小搜索，再增加可恢复多代、预算和封存认证；论文算法留在各自包中。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P8.1 候选池与分数向量 | papers/skill_search/ 建一个入口类，先只收集已评测候选。 | [EvoHarness-proto/agents/skill_search/pool.py](EvoHarness-proto/agents/skill_search/pool.py) → `validate_score_vector` | 每个 case 都有有效结果才进入可比较集合；先不用复杂前沿。 |
| P8.2 父代选择 | 类中先实现单一确定规则，再试替换选择策略。 | [EvoHarness-proto/agents/skill_search/selection.py](EvoHarness-proto/agents/skill_search/selection.py) → `ParentSampler` | 同池与 RNG 状态选择序列可解释；案例领先前沿不冒充任意 Pareto 集。 |
| P8.3 一次变异 | 同一类新增 mutation，通过失败证据生成受限 Prompt/Skill patch。 | [EvoHarness-proto/agents/skill_search/mutator.py](EvoHarness-proto/agents/skill_search/mutator.py) → `apply_candidate_patch` | 超出 mutable_paths 或改坏结构被拒；变异不改活动制品。 |
| P8.4 一代外循环 | evolution/controller.py 接 propose→evaluate→select，先只运行一代。 | [EvoHarness-proto/agents/skill_search/controller.py](EvoHarness-proto/agents/skill_search/controller.py) → `ControllerConfig` | FakePolicy 跑通一个闭环，论文不直接调用私有评分/发布函数。 |
| P8.5 多代和断点 | controller.py 分阶段持久化父代、patch、结果与 RNG 状态。 | [EvoHarness-proto/agents/skill_search/controller.py](EvoHarness-proto/agents/skill_search/controller.py) → `CONTROLLER_ALGORITHM_VERSION` | 在阶段边界中断再恢复，不重抽父代、不重算已有结果。 |
| P8.6 持久预算与结算 | runtime/budget.py 从 P3 最小计数扩展成 reserve/settle/reconcile。 | [EvoHarness-proto/evoharness/governance/budget_gateway.py](EvoHarness-proto/evoharness/governance/budget_gateway.py) → `BudgetRecord` | 变异、Judge、重试、失败都计费；恢复不重复扣账。 |
| P8.7 冻结证据与反例反馈 | SearchEvidence 仅投影可公开反馈，论文类消费它生成下一提案。 | [EvoHarness-proto/agents/skill_search/feedback.py](EvoHarness-proto/agents/skill_search/feedback.py) → `compile_feedback` | 反例引用真实 Trace；未测失败不伪装为低分证据，封存内容不投给 proposer。 |
| P8.8 封存认证 | evaluator.py 加独立 sealed 服务/访问隔离，论文只获准入结果。 | [AgentPilot-proto/agentpilot/src/agentpilot/evaluation/sealed/service.py](AgentPilot-proto/agentpilot/src/agentpilot/evaluation/sealed/service.py) → `SealedHoldoutController` | 登记查询与失败次数；不用 test 反复选第二名；隔离未实现则标明能力缺口。 |

**阶段检查点**：即使没有得到更好的候选，也能完整解释一次搜索的选择、成本与失败原因。

#### 7.2.10 P9：其他方向按需选修（11 步，不要求全部做完）

**本阶段学什么**：P1—P8 是主学习路线；下面每一行是独立研究入口，选一个方向继续细拆，不同时开发。

| 步骤 | 这次只实现什么 / 主要修改文件 | 参考源码与阅读入口 | 怎么判断学会了 |
| --- | --- | --- | --- |
| P9.1 模型或工具路由 | papers/<idea>/ 一个类实现 model.routing 或 tools.selection，先二选一。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `AgentLoopConfig` | 同一题切换策略，记录最终可见工具/模型；不把路由判断加到 Loop。 |
| P9.2 Prompt/学习策略进化 | 单独 papers/<method>/ 实现 proposer/selector；先只优化一个 Prompt 制品。 | [AgentPilot-proto/agentpilot/src/agentpilot/policy/ucb/arm_allocator.py](AgentPilot-proto/agentpilot/src/agentpilot/policy/ucb/arm_allocator.py) → `ArmAllocator` | 参考预算/方向分配边界而非声称照搬论文；切策略不重写执行器。 |
| P9.3 反例审查扩展 | 单个 papers/reflexion.py 先消费失败证据并返回反思提案。 | [AgentPilot-proto/agentpilot/src/agentpilot/policy/proposer/counterexample_review.py](AgentPilot-proto/agentpilot/src/agentpilot/policy/proposer/counterexample_review.py) → `review_issues` | 反思有证据引用；能辨别纯附加能力与需要替换 Runner 的多轮方法。 |
| P9.4 最小通讯机制 | runtime/messaging.py 定义 Envelope 和有界本地 Inbox，只做 send/receive。 | [kitagent-proto/src/agent_runtime/core/bus/envelope.py](kitagent-proto/src/agent_runtime/core/bus/envelope.py) → `JsonRpcRequest` | 同 ID 去重、错误目标拒绝；此时无网络 daemon，也不做团队拓扑。 |
| P9.5 消息注入策略 | 默认/论文类实现 message.routing，在安全点消费 steer；控制消息身份另验。 | [pi-proto/packages/agent/src/types.ts](pi-proto/packages/agent/src/types.ts) → `getSteeringMessages` | 普通外部数据不能当管理员取消/审批；模型上下文只在安全点改变。 |
| P9.6 父子 Agent | Runner 添加一次 fork-return，传 TaskContract 与权限/预算交集。 | [vk-agent-proto/agents/subagent.py](vk-agent-proto/agents/subagent.py) → `get_sub_agent_config` | 子调用单独上下文与 Trace；返回产物引用，不拷贝全部历史。 |
| P9.7 图执行论文 | papers/<graph_method>/ 一个入口类提供 Runner，先只做两节点 DAG。 | [kitagent-proto/src/agent_runtime/core/engine/base.py](kitagent-proto/src/agent_runtime/core/engine/base.py) → `ExecutionEngine` | 节点模型/工具全走网关；再按目标论文添加边/Prompt 优化，非一次完成全图算法。 |
| P9.8 信息流安全论文 | papers/<security_method>/ 从来源标签传播开始，之后再加专用控制流 Runner。 | [kitagent-proto/src/agent_runtime/core/tools/base.py](kitagent-proto/src/agent_runtime/core/tools/base.py) → `ToolInvocationContext` | 这是可信运行身份/工具边界的工程参考，不是该论文算法；先用模拟用例验证标签不能被摘要洗掉。 |
| P9.9 代码/工具候选 | Realization Adapter 在隔离环境生成并评测一个新工具，先不改学习器。 | [AgentPilot-proto/agentpilot/src/agentpilot/realization/base.py](AgentPilot-proto/agentpilot/src/agentpilot/realization/base.py) → `CodingHarness` | 构建/诊断回执绑定代码 hash，执行不挂宿主凭据；通过同一采用门。 |
| P9.10 未知结果恢复 | runtime/recovery.py 单独实现工具执行意图与回执对账。 | [kitagent-proto/src/agent_runtime/core/graph/recovery.py](kitagent-proto/src/agent_runtime/core/graph/recovery.py) → `ToolInvocationRecord` | 模拟执行后进程中断，恢复不盲目重放写操作；不同时开发学习器。 |
| P9.11 学习器自改进 | 另建论文类，仅在白名单中允许修改 proposer 制品，固定外部元评测。 | [AgentPilot-proto/agentpilot/src/agentpilot/realization/base.py](AgentPilot-proto/agentpilot/src/agentpilot/realization/base.py) → `CodingHarness` | 把新 proposer 当候选制品评测/采用；评分器与授权不随它改变，可跨代回滚。 |

**阶段检查点**：证明新方向能以论文类/包接入，默认 Agent 仍是同一个最简循环。

**跨阶段约束**：P4/P5 的新策略先用 FakeLLM 验证逻辑；真实效果对比统一放到 P6 之后。P7/P8 的论文包可以内部变大，但不得把同一篇论文拆到全局 Context/Memory/Skill 目录。没有显著改进同样是合法实验结果。

### 7.3 长期保留的验证

- **Loop/协议**：直接回答、多工具、错误结果、终止/取消、调用配对和协议适配。
- **装配/隔离**：替换、叠加顺序、冲突、资源释放、并发 Agent 状态不串线。
- **执行约束**：改参后重新授权、宿主拒绝不可覆盖、未知 effects、ASK 超时、子运行不扩权。
- **实验完整性**：候选/基线隔离、无 test 反馈进入搜索、按制品版本评分、无效测量不冒充改进。
- **发布/恢复**：过期 base 被拒、同制品认证/采用、未知副作用不盲目重放、断点结算和回滚。

以上验证保证通用 Harness 的契约；论文效果须由其冻结实验计划和真实测量另行回答。
