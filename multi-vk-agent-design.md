# multi-vk-agent 架构设计文档：从单自进化 Agent 到多智能体协作、协同进化与社区

> **定位**：本文是 [vk-agent-design.md](file:///Users/vinayking/Documents/work/obsidian/nlp_llm/agent/project/vk-agent/vk-agent-design.md) 的上层演进蓝图。
>
> 核心理念不是另起炉灶重写一套多智能体框架，而是**把单体的自进化 `vk-agent` 作为“通用智能体公民（General Agent Citizen / Node）”**，在其上生长出 **多智能体协作（Collaboration）→ 协同进化（Co-Evolution）→ 多智能体社区（Community）** 三层研究平台，并同样保持“**每篇论文一个独立扩展包，零改框架**”的科研友好风格。

---

## 第一部分：总体愿景与四层演进架构

单体 `vk-agent` 解决的是“**一个 Agent 如何执行任务并让自己变强**”；`multi-vk-agent` 解决的是“**一群具备自进化能力的异构 Agent 如何分工协作、共同演化，并在受治理的社区中长期存活与增值**”。

```mermaid
flowchart TB
    subgraph L3["Layer 3: 多智能体社区与治理 (Community & Security)"]
        MKT["任务市场 (发单 / 竞标 / 租约 / 独立验收)"]
        COM["公共知识与技能池 (Skill Commons & 共享记忆)"]
        REP["身份、专长画像与声誉经济 (Reputation & Token Budget)"]
        SEC["社区安全治理 (防投毒传染 / 跨体权限隔离 / 熔断)"]
    end

    subgraph L2["Layer 2: 协同进化引擎 (Co-Evolution)"]
        POP["种群管理器 Population (多 AgentSpec 谱系与版本)"]
        CRED["归因分析器 (Credit Assignment: 定位团队成败贡献)"]
        CE1["角色特化进化 (同质通用体 -> 互补专家群)"]
        CE2["红蓝对抗进化 (Red-Team vs Blue-Team 动态互评)"]
        CE3["跨体技能传播 (发布 -> 认证 -> 检索 -> 本地 Fork 适配)"]
        CE4["团队拓扑与预算进化 (GPTSwarm / UCB / Pareto)"]
    end

    subgraph L1["Layer 1: 多智能体协作基础设施 (Collaboration Runtime)"]
        BUS["MessageBus & Blackboard (点对点 / 广播 / 黑板 / 防循环跳数)"]
        COORD["可插拔协作拓扑 (Manager-Worker / Debate / DAG / Swarm)"]
        MTREE["跨体轨迹树 (correlation_id 串联全局 Trace 与总预算)"]
    end

    subgraph L0["Layer 0: 单体通用自进化引擎 (vk-agent 实例群)"]
        A1["vk-agent #1 (AgentSpec v3 + 私有记忆/Skill)"]
        A2["vk-agent #2 (AgentSpec v5 + 专属论文扩展)"]
        A3["vk-agent #3 (AgentSpec v2 + 安全审查扩展)"]
    end

    L3 --> L2
    L2 -->|"更新种群 AgentSpec 与共享 Skill"| L0
    L1 <--> L0
    MTREE -->|"全局交互 Trace"| CRED
    CRED --> POP
    COM <--> L0
    SEC -.拦截与审计.-> BUS
    SEC -.准入审查.-> COM
```

---

## 第二部分：三大核心研究方向的设计拆解

### 2.1 方向一：多智能体协作（Multi-Agent Collaboration）

把“怎么干活”留在单体 `vk-agent`，把“谁和谁配合、怎么传信息、何时结束”抽成独立协作层：

1. **三种基础通信原语（避免信息爆炸）**：
   - **Direct Message / Handoff**：点对点结构化消息（带发送者、接收者、任务意图、预算余额）。
   - **Shared Blackboard（黑板 / 共享产物区）**：所有 Agent 只传递**产物引用（Artifact ID / 路径）和摘要**，不把整段原始上下文到处复制，避免 $O(N^2)$ Token 爆炸。
   - **Task Contract（任务契约）**：委派任务必须显式包含 `goal`（目标）、`acceptance_criteria`（验收标准）、`budget_limit`（Token/轮次上限）与 `permission_scope`（授权边界）。
2. **可插拔协作拓扑（每篇协作论文一个独立扩展）**：
   - **层级委派 + 独立验收（Manager-Worker-Reviewer）**：拆任务 → 派工 → 执行提交产物 → 独立验收人核验（放行或打回返工）。
   - **多智能体辩论与共识（Debate / MoA）**：多个异构 `vk-agent` 独立作答 → 交叉质疑与反例审查 → 裁判或投票收敛。
   - **可微分/可进化图拓扑（GPTSwarm / DAG）**：节点是独立 `vk-agent`，边是消息路由与权重，支持按任务动态路由。
   - **去中心化自由组队（Swarm / Market）**：没有固定主控，Agent 根据自身专长和黑板状态自主认领子任务。

---

### 2.2 方向二：多智能体协同进化（Co-Evolution）

单 Agent 自进化容易陷入局部最优或过拟合固定评测集；多 Agent 协同进化让群体在交互中产生**涌现能力**。系统抽象出 4 类核心协同进化范式，均可作为独立论文包接入：

| 协同进化范式 | 进化对象 | 核心机制 | 解决的核心科学问题 |
| --- | --- | --- | --- |
| **1. 角色特化协同进化**<br>（Role Emergence） | 每个 Agent 各自的 `AgentSpec`（Prompt + Skills + Tools） | 从一组同质通用 `vk-agent` 出发，根据团队任务表现和分工归因，各体独立进化自己的 Skill 与偏好，自然涌现出“规划者 / 编码者 / 调试者 / 审查者” | 通用智能体如何从零涌现专业分工，而非人工硬写角色 Prompt |
| **2. 红蓝对抗协同进化**<br>（Adversarial Co-Evolution） | Red Agent（攻击/找漏洞）与 Blue Agent（执行/防御）的 `AgentSpec` | 红方专门进化构造边界用例、对抗样本或越狱攻击的 Skill；蓝方进化修复、验证与防御 Skill，**双方互为动态 `Evaluator`** | 解决固定 Benchmark 过拟合，并与你的 **Agent 安全研究**直接打通 |
| **3. 跨体文化/技能传播**<br>（Cultural Transmission） | 公共 `Skill Commons` + 个体私有 Skill | Agent A 经过真实任务验证并认证通过的 Skill 发布到公共池；Agent B 检索下载后在自身上下文中试用、打分并 **Fork 微调** | 单个 Agent 学会的经验如何让整个群体复用，同时避免劣质经验污染群体 |
| **4. 团队拓扑与归因进化**<br>（Topology & Credit） | 协作边权重 + 团队编成 + 预算分配策略 | 基于全局 `TraceTree` 做 **Credit Assignment（信用分配）**，结合 GPTSwarm / UCB / GEPA（质量 vs 团队总 Token 的 Pareto）优化团队结构 | 解决“团队成功/失败时到底该奖励或修改哪个 Agent”的归因难题 |

---

### 2.3 方向三：多智能体社区（Multi-Agent Community）

当多个长期存活（Long-lived）的 `vk-agent` 共存在一个持久环境里时，需要引入轻量、清晰的“社会制度”而非任由它们无限群聊：

```mermaid
sequenceDiagram
    actor Human as 人类 / 外部需求
    participant MKT as 任务市场 (Task Market)
    participant A1 as Agent A (执行者)
    participant A2 as Agent B (验收/审查者)
    participant COM as 技能与知识公共池 (Commons)
    participant SEC as 安全门禁 (Governance)

    Human->>MKT: 发布任务 + 验收条件 + Token 预算
    MKT->>A1: 依据专长画像/声誉分配租约 (Lease)
    A1->>COM: 检索社区高分 Skill 与空间知识
    A1->>A1: 单体 vk-agent 执行循环 (含上下文折叠与权限底线)
    A1->>MKT: 提交产物 Artifact + Trace 摘要
    MKT->>A2: 派发独立验收 (Review Gate)
    alt 验收通过
        A2-->>MKT: 签署通过 + 更新 A1 声誉与预算结算
        A1->>SEC: 提交本轮沉淀的候选 Skill
        SEC->>SEC: 沙箱安全检查 + 冻结集认证 (防投毒/防退化)
        SEC->>COM: 认证通过，发布至公共 Skill 池
    else 验收不通过
        A2-->>MKT: 返回结构化反例与返工意见
        MKT-->>A1: 触发反思与局部自进化后重试
    end
```

社区的 **4 个核心机制**：
1. **身份、专长与声誉（Identity & Reputation）**：每个 Agent 拥有持久档案（擅长领域、历史任务通过率、平均 Token 效率、安全违规记录），作为任务分配与投票加权的依据。
2. **三级记忆隔离（Private / Space / Commons）**：
   - **Private Memory**：个体私有经验与偏好；
   - **Space Memory**：项目/小组共享上下文（如某个代码库约定）；
   - **Community Commons**：经过认证、带来源溯源（Provenance）和冲突记录的公共知识与 Skill 库。
3. **Token 预算与租约经济（Budget & Lease）**：任务执行前预留预算、超时回收租约、按验收结果结算，从根源消灭“多 Agent 礼貌互吹烧光 Token”的常见问题。
4. **多智能体安全治理（Multi-Agent Security —— 重点研究方向）**：
   - **防投毒传染（Contagion Defense）**：对跨 Agent 消息、黑板产物和公共记忆打上 **污点标签（Taint / Provenance）**；外部不可信输入进入 Agent A 后，不能顺着消息或共享 Skill 链式劫持 Agent B。
   - **防困惑代理人（Confused Deputy Prevention）**：权限不随消息自动传递——低权限 Agent A 请求高权限 Agent B 代执行 `run_shell` 时，必须经过委派权限交集校验与宿主底线裁决。
   - **公共 Skill 准入安全闸**：任何个体向社区提交新 Skill 前，必须通过静态规则检查 + 沙箱回放 + 冻结集不退化认证，防止后门 Skill 在社区传播。
   - **群体熔断机制**：通信最大跳数（Max Hops）、群聊最大轮次、异常高频互发熔断。

---

## 第三部分：现在写单 Agent 时顺手留好的 4 个“零成本预留口”

你**现在完全不需要急着写多智能体代码**，只要在实现单 `vk-agent`（Phase 1 ~ 5）时顺手遵守下面 4 条极轻量的习惯，未来无缝升级到 `multi-vk-agent` 时，**单体代码零重写**：

| 预留习惯 | 单 Agent 阶段的做法（几乎零成本） | 升级到多 Agent 时的巨大收益 |
| --- | --- | --- |
| **1. 无全局可变单例** | 所有状态（消息、工具、权限、Token、扩展实例）都绑定在具体 `Harness` 实例上，禁止模块级全局变量 | 单进程内可同时并发运行 10 个互不干扰的 `vk-agent` 实例 |
| **2. 存储路径可注入** | 记忆、Skill、Trace 目录由 `state_dir` 参数传入（默认 `.vk-agent/`），不写死全局路径 | 每个 Agent 只需传 `.vk-agent/agents/<agent_id>/`，立刻实现物理状态隔离 |
| **3. `Trace` 预留 3 个链路字段** | `Trace` 顺手带上 `agent_id`、`run_id`、`correlation_id`（单 Agent 时 `correlation_id == run_id`） | 多 Agent 协作时天然串成完整调用树，直接喂给归因分析（Credit Assignment）与可视化 |
| **4. `AgentSpec` 纯数据化** | 保持 `AgentSpec` 为可 JSON 序列化/反序列化、可深拷贝和 diff 的纯 dataclass | 天然成为多智能体种群（`Population`）里的个体基因，支持繁殖、变异、跨体克隆与回滚 |

---

## 第四部分：可从现有 `*-proto` 直接复用的多体设计

你目录里已有的几个 `*-proto` 其实已经为多智能体准备好了大量可借鉴的工程模块：

| 目标能力 | 直接可参考的 `*-proto` 源码 | 借鉴要点 |
| --- | --- | --- |
| **跨体链路追踪** | `kitagent-proto/src/agent_runtime/core/events/` | `correlation_id` 继承、子 Agent 独立 JSONL 写文件同时桥接到父观察流，不污染父日志 |
| **任务市场、租约、预算与独立验收** | `EvoHarness-proto/evoharness/` | 任务拆解、租约领取、Token 预算预留与回执结算、独立验收人（Review Gate）、空间隔离知识库（带来源与冲突记录） |
| **最简父子协作原语** | `vk-agent-proto/agents/subagent.py` | 轻量 fork-return 子代理模式（隔离上下文、按类型裁剪工具） |
| **跨体共享技能与预算分配** | `AgentPilot-proto/agentpilot/src/agentpilot/policy/ucb/` 与 `evaluation/` | OpenSpace 跨 Agent 共享验证工作流思想、UCB 团队/策略预算分配、配对密封评测 |

---

## 第五部分：多智能体目录扩展与渐进开发阶段（M0 ~ M5）

在单体 `vk-agent` 根目录下新增一个完全解耦的 `society/` 包（不反向污染单体内核），延续“**默认基线 + 独立论文包**”模式：

```text
vk-agent/
├── (单体核心: models.py, llm.py, tools.py, harness.py, loop.py, defaults/, papers/)
└── society/                       # 多智能体层（只依赖单体 Harness 公共接口）
    ├── node.py                    # AgentNode: 为单个 vk-agent 赋予身份、隔离目录与邮箱
    ├── bus.py                     # MessageBus + Blackboard + 跳数/预算熔断
    ├── trace_tree.py              # 跨体调用树 TraceTree 与全局统计
    ├── security.py                # 跨体污点追踪、委派权限交集与社区安全闸
    ├── commons.py                 # 公共 Skill 池、三级记忆空间与声誉账本
    ├── population.py              # 多 AgentSpec 种群管理与 Credit Assignment 接口
    └── papers/                    # ★ 多智能体独立论文包（每篇论文独立隔离）
        ├── manager_worker/        # 层级派工与独立验收
        ├── debate/                # 多智能体辩论与共识
        ├── gptswarm/              # 图拓扑协作与边权重进化
        ├── red_blue_coeval/       # 红蓝对抗协同进化
        ├── role_emergence/        # 同质通用体角色特化涌现
        ├── skill_market/          # 跨体技能传播与声誉市场
        └── contagion_defense/     # 跨体提示词注入与投毒传染防御论文
```

### 分阶段推进路线（每步独立可测、不急于一步到位）

```mermaid
flowchart LR
    M0["M0: 完成单体 vk-agent<br/>(遵守 4 条多体预留习惯)"]
    M1["M1: 多实例节点 + 消息总线<br/>(跑通多 Agent 通信与追踪)"]
    M2["M2: 多智能体协作范式<br/>(派工验收 / 辩论 / 图拓扑)"]
    M3["M3: 协同进化引擎<br/>(归因 / 技能传播 / 红蓝对抗)"]
    M4["M4: 智能体社区制度<br/>(市场 / 声誉 / 三级记忆 / 经济)"]
    M5["M5: 多体安全与防传染<br/>(污点追踪 / 防越权 / 攻防评测)"]
    M0 --> M1 --> M2 --> M3 --> M4 --> M5
```

#### M0：单体底座与 4 条预留（当前阶段）
- 按 [vk-agent-design.md](file:///Users/vinayking/Documents/work/obsidian/nlp_llm/agent/project/vk-agent/vk-agent-design.md) 完成单 `vk-agent` Phase 1 ~ 4，并严格落实现有 4 条预留（无全局单例、`state_dir` 可注入、`Trace` 带 `agent_id`/`correlation_id`、`AgentSpec` 纯数据化）。

#### M1：多实例运行时与消息底座
- **Step M1.1（`society/node.py`）**：包装 `AgentNode`，给每个 `vk-agent` 分配 `agent_id`、独立 `state_dir`、独立 `AgentSpec` 与预算配额。
- **Step M1.2（`society/bus.py`）**：实现异步 `MessageBus`（点对点 / 广播）与共享 `Blackboard`（只传 Artifact 引用），内置最大通信跳数与总预算熔断。
- **Step M1.3（`society/trace_tree.py`）**：用 `correlation_id` 串联所有参与 Agent 的局部 `Trace`，输出完整多体交互树与成本分布。

#### M2：可插拔多智能体协作（Collaboration）
- **Step M2.1**：定义 `SocietyExtension` 统一接口，实现最简 `manager_worker`（拆解 → 派工 → 独立验收打回/通过）。
- **Step M2.2**：实现去中心化 `debate`（多异构 `vk-agent` 独立解题 → 互相挑刺 → 裁判综合）。
- **Step M2.3**：实现 `gptswarm` 图拓扑协作，支持基于节点输出动态路由。

#### M3：多智能体协同进化（Co-Evolution）
- **Step M3.1（`society/population.py`）**：管理一组 `AgentSpec` 的种群谱系、版本快照，以及基于 `TraceTree` 的基础归因接口（Credit Assignment）。
- **Step M3.2（`papers/skill_market/`）**：打通跨体 Skill 传播（个体认证发布 → 公共库检索 → 他体下载试用并本地 Fork 演化）。
- **Step M3.3（`papers/role_emergence/`）**：实验同质通用 `vk-agent` 群在多类混合任务下如何自发分化出不同专长的 Skill 库。
- **Step M3.4（`papers/red_blue_coeval/`）**：搭建红蓝对抗循环（Red Agent 进化找漏洞/攻击策略 vs Blue Agent 进化修复/防御策略，互为动态评测器）。

#### M4：多智能体社区与制度（Community）
- **Step M4.1**：引入持久 `AgentProfile` 与声誉分（Reputation），任务路由与投票权重按历史实绩动态调整。
- **Step M4.2**：建立轻量任务市场（发单 → 认领租约 → 预算预留 → 独立验收 → 结算），借鉴 `EvoHarness-proto/evoharness/`。
- **Step M4.3**：打通 Private / Space / Commons 三级记忆空间，支持来源追溯与冲突检测。

#### M5：多智能体安全与防传染（Security）
- **Step M5.1**：实现跨体委派权限交集校验，验证低权限 Agent 无法借高权限 Agent 越权执行危险工具（Confused Deputy 防御）。
- **Step M5.2**：在 `MessageBus` 与 `Commons` 加入污点追踪（Taint Tracking）与公共 Skill 安全准入闸，防御间接提示词注入在社区内链式传染。
- **Step M5.3**：结合 M3.4 的红蓝对抗，形成多智能体安全攻防基准测试。

---

## 总结：单 Agent 与多 Agent 的关系

> **先用单 `vk-agent` 把“一个聪明、安全、会折叠、会自进化的个体”打磨到极致；同时守住 4 条轻量预留习惯。**
> 等单体跑顺后，`multi-vk-agent` 只需在外面套一层 `society/`，让多个 `vk-agent` 坐进同一个消息总线和公共空间，协作、协同进化、社区与多体安全就能水到渠成地长出来。
