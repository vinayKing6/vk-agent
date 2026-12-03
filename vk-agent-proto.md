# vk-agent-proto 模块架构解析

> 本文基于 `vk-agent-proto` 实际源码梳理（`agents/` 下共 **32 个 Python 模块、10,092 行代码**，另含 `web/` 原生前端与 `tests/` 测试集），用于理清原项目各模块职责、依赖关系与架构痛点，作为新项目从最简 Agent Loop 逐步演进的蓝图。

---

## 1. 架构全景图

`vk-agent-proto` 本质上是一个本地 **Agent Runtime / Harness**：模型只负责推理与发出工具调用意图，Runtime 负责协议适配、工具校验与权限边界、上下文压缩/折叠、持久化、长期记忆、MCP 外部工具、子 Agent 以及 Skills 在线自进化。

```mermaid
flowchart TB
    subgraph Entry["1. 入口与交互层"]
        CLI["main.py (CLI / REPL)"]
        WEB["web.py (本地 HTTP + SSE)"]
        UI["ui.py (终端渲染)"]
        FE["web/ (原生 HTML/CSS/JS)"]
        CFG["config.py (环境与协议配置)"]
        FE <--> WEB
        CLI --> UI
        CLI --> CFG
        WEB --> CFG
    end

    subgraph Core["2. 核心编排层 (Agent Harness)"]
        AGENT["agent.py (Agent 上帝类, 1924L)"]
        TR["tool_runtime.py (参数校验与权限拦截)"]
        CR["context_runtime.py (上下文预检与记忆召回)"]
        CP["checkpoints.py (工具断点日志与崩溃恢复)"]
        ST["streaming.py (流式重试回滚隔离)"]
        BG["background_jobs.py (后台有界学习队列)"]
        AGENT --- TR
        AGENT --- CR
        AGENT --- CP
        AGENT --- ST
        AGENT --- BG
    end

    subgraph PromptUtil["3. Prompt 与校验层"]
        PROMPT["prompt.py (动态 System Prompt)"]
        FM["frontmatter.py (YAML Frontmatter 解析)"]
        VAL["validation.py (本地 JSON Schema 校验)"]
    end

    subgraph Cap["4. 工具与外部能力层"]
        SCHEMAS["tool_schemas.py (内置工具 Schema)"]
        TOOLS["tools.py (内置工具执行与权限规则)"]
        MCP["mcp_client.py (手写 stdio JSON-RPC MCP)"]
        SUB["subagent.py (子 Agent 类型定义)"]
        TRUST["project_trust.py (项目配置指纹信任)"]
        TOOLS --> SCHEMAS
    end

    subgraph Ctx["5. 上下文、记忆与会话层"]
        SESS["session.py (会话读写)"]
        SMEM["session_memory.py (结构化会话折叠)"]
        TRES["tool_results.py (历史工具结果就地压缩)"]
        RSTOR["result_storage.py (大工具结果落盘引用)"]
        MEM["memory.py (项目隔离文件型长期记忆)"]
    end

    subgraph SkillEvo["6. Skills 与自进化层"]
        SKILLS["skills.py (Skill 发现/检索/执行)"]
        SEVO["skill_evolution.py (版本快照/审计/统计)"]
        OSEVO["online_skill_evolution.py (在线抽取与 add/merge/discard)"]
        SCAND["skill_candidates.py (候选提案暂存/发布/回滚)"]
        PROV["provenance_reader.py (演化证据索引读取)"]
        MAINT["maintenance.py (临时产物清理)"]
        SKILLS --> SEVO
        SCAND --> SEVO
        MAINT --> SEVO
    end

    subgraph Eval["7. 评测层"]
        EFOLD["eval_folding.py (会话折叠成对评测)"]
        OEVAL["online_skill_eval.py (在线 Skill 演化回放评测)"]
    end

    subgraph Store["8. 基础存储层"]
        STORAGE["storage.py (原子写 / 文件锁 / JSONL)"]
        DISK[("本地磁盘 .vk-agent/ 与 ~/.vk-agent/")]
        STORAGE --> DISK
    end

    CLI --> AGENT
    WEB --> AGENT
    AGENT --> PROMPT
    AGENT --> TOOLS
    AGENT --> MCP
    AGENT --> SUB
    AGENT --> SESS
    AGENT --> SMEM
    AGENT --> SKILLS
    AGENT --> OSEVO
    TR --> TOOLS
    TR --> VAL
    CR --> MEM
    CR --> TRES
    CP --> RSTOR
    PROMPT --> MEM
    PROMPT --> SKILLS
    PROMPT --> SUB
    PROMPT --> TOOLS
    SESS --> STORAGE
    MEM --> STORAGE
    MEM --> FM
    RSTOR --> STORAGE
    SEVO --> STORAGE
    SEVO --> FM
    SCAND --> STORAGE
    TRUST --> STORAGE
    SKILLS --> FM
    SUB --> FM
    EFOLD --> AGENT
    OEVAL --> SEVO
```

---

## 2. 单轮请求核心执行链路

```mermaid
sequenceDiagram
    actor User as 用户 (CLI / Web)
    participant A as Agent (agent.py)
    participant Ctx as Context / Memory / Skills
    participant LLM as 模型 API (OpenAI / Anthropic)
    participant TR as ToolRuntime & Checkpoints
    participant T as Tools / MCP / SubAgent

    User->>A: chat(user_message)
    opt 首次运行且非 plan 模式
        A->>T: MCP 懒加载连接 & 合并工具定义
    end
    A->>Ctx: 捕获上轮 Skill 反馈 + 检索注入相关 Skills
    A->>Ctx: 异步预取相关长期 Memory (带超时上限)

    loop Agent Loop (while True)
        A->>Ctx: _prepare_model_context (工具结果压缩 + 阈值折叠)
        A->>LLM: 流式请求 (带指数退避重试 + 失败回滚)
        LLM-->>A: 文本增量 / 思考增量 / tool_calls

        alt 无 tool_calls
            A-->>User: 输出最终回答 & 统计费用
            Note over A: break 退出循环
        else 有 tool_calls
            A->>TR: _begin_tool_round (记录断点日志)
            loop 遍历本轮工具调用 (只读工具支持并发)
                TR->>TR: JSON Schema 校验 + 权限检查 / 用户确认
                TR->>T: 执行内置工具 / MCP / Skill / SubAgent / Compact / Plan
                T-->>TR: 原始结果
                TR->>TR: 大结果落盘 (result_storage) + 更新 checkpoint
            end
            A->>A: 将 tool_result 写回消息历史
        end
    end

    A->>Ctx: 后台调度 Skill usage tracking & 保存待抽取窗口
    A->>Ctx: _auto_save() 持久化会话快照
```

---

## 3. 全量模块清单（按功能域划分）

### 3.1 入口与交互层

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/config.py` | 105 | `load_env_file`, `resolve_api_config`, `resolve_agent_options` | 统一读取 `.env` 与环境变量，判定 OpenAI 还是 Anthropic 协议，组装公共运行参数 |
| `agents/main.py` | 581 | `parse_args`, `main` | CLI 入口，支持一次性任务（one-shot）、交互式 REPL、`/` 斜杠命令及会话恢复 |
| `agents/web.py` | 729 | `WebAgent`, `Conversation`, `WebApp`, `WebServer`, `WebHandler` | 零第三方依赖的本机 HTTP + SSE 适配层，提供 `/api/*` 与静态页面托管 |
| `agents/ui.py` | 386 | `print_welcome`, `print_tool_call`, `print_tool_result`, `start_spinner` | 基于 Rich 的终端渲染、工具输出格式化、确认提示与费用展示 |
| `web/` | — | `index.html`, `app.js`, `chat-view.mjs`, `conversation-state.mjs`, `chat-scroll.mjs`, `styles.css` | 原生 HTML/CSS/JS 前端工作台，通过 SSE 渲染对话、思考流、工具状态和权限确认 |

### 3.2 核心编排层（Harness + 5 个 Mixin）

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/agent.py` | 1,924 | `Agent`, `TokenUsage`, `RunResult` | 核心编排类，包含双协议主循环（`_chat_openai` / `_chat_anthropic`）、流式调用、预算控制、Plan Mode、会话折叠、子 Agent 派生与工具分发 |
| `agents/tool_runtime.py` | 34 | `ToolExecution` (Mixin) | 统一双协议的工具执行前校验：Schema 校验、权限检查、用户二次确认、异常兜底 |
| `agents/context_runtime.py` | 68 | `ContextRuntime` (Mixin) | 上下文预检（工具结果压缩 + 阈值折叠触发）、字节估算以及超时受控的 Memory 召回 |
| `agents/checkpoints.py` | 87 | `ToolCheckpoints` (Mixin) | 工具调用持久断点（`not_started` / `running` / `completed` / `unknown`），确保崩溃或中断后不重复执行不确定副作用 |
| `agents/streaming.py` | 31 | `StreamAttempts` (Mixin) | 隔离流式重试时的半截输出，防止失败重试污染最终回答与学习数据 |
| `agents/background_jobs.py` | 169 | `BackgroundSkillTasks` (Mixin) | 主 Runtime 持有的有界后台任务队列，负责 Skill 学习任务的并发限制、落盘恢复与优雅退出 |

### 3.3 Prompt 与基础解析校验层

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/prompt.py` | 243 | `build_system_prompt`, `load_claude_md`, `get_git_context` | 动态拼装系统提示词（模板 + 环境信息 + Git 状态 + `CLAUDE.md`/`@include`/规则 + Memory/Skills/SubAgent/延迟工具清单） |
| `agents/frontmatter.py` | 47 | `FrontmatterResult`, `parse_frontmatter`, `format_frontmatter` | Memory 与 `SKILL.md` 共用的 YAML Frontmatter 解析与序列化 |
| `agents/validation.py` | 29 | `validate_schema`, `validate_json` | 基于 `jsonschema` 的纯本地参数校验，禁止拉取外部 Schema 引用 |

### 3.4 工具、权限与外部扩展层

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/tool_schemas.py` | 200 | `ToolDef`, `tool_definitions` | 定义 14 个内置工具的 JSON Schema（文件读写编辑、glob、grep、shell、skill、compact、plan、agent、tool_search 等） |
| `agents/tools.py` | 835 | `execute_tool`, `check_permission`, `FileVersion`, `get_active_tool_definitions` | 实现内置文件/搜索/Shell 工具、编辑前必读与 mtime 校验、延迟工具激活、危险命令检测与多模式权限系统 |
| `agents/mcp_client.py` | 460 | `McpConnection`, `McpManager`, `BorrowedMcpManager` | 无 SDK 依赖的手写 stdio JSON-RPC 2.0 MCP 客户端，负责拉起外部 MCP Server、工具发现（`mcp__server__tool`）与调用路由 |
| `agents/subagent.py` | 197 | `get_sub_agent_config`, `get_available_agent_types`, `build_agent_descriptions` | 定义内置子 Agent（`explore`、`plan`、`general`）及自定义子 Agent 发现机制 |
| `agents/project_trust.py` | 42 | `project_fingerprint`, `is_project_trusted`, `trust_project` | 对项目级配置快照生成指纹并记录用户信任授权（用于保护高风险配置加载） |

### 3.5 上下文、记忆与会话层

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/session.py` | 79 | `save_session`, `load_session`, `list_sessions`, `save_folded_session_memory` | 按项目目录隔离保存与恢复对话历史、运行状态及折叠记忆 |
| `agents/session_memory.py` | 230 | `build_openai_transcript`, `build_anthropic_transcript`, `parse_folded_memory`, `format_folded_memory` | 会话级结构化折叠（支持单 JSON 或三路并行提取：任务进度、下一步计划、工具使用经验） |
| `agents/tool_results.py` | 84 | `compact_tool_results` | 纯内存、无外部依赖的历史工具结果就地压缩，按上下文利用率与空闲时间裁剪旧输出 |
| `agents/result_storage.py` | 49 | `persist_tool_result` | 超大工具输出一次性落盘，仅在上下文与断点日志中保留有界预览与文件路径引用 |
| `agents/memory.py` | 490 | `MemoryEntry`, `MemoryPrefetch`, `save_memory`, `start_memory_prefetch`, `build_memory_prompt_section` | 项目隔离的文件型长期记忆系统（YAML frontmatter + 索引 + 基于小模型侧查询的相关记忆异步预取） |

### 3.6 Skills 与在线自进化层

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/skills.py` | 450 | `SkillDefinition`, `discover_skills`, `retrieve_relevant_skills`, `execute_skill` | 扫描项目级/用户级 `SKILL.md`，检索相关 Skill 注入上下文，支持 `inline` / `fork` 两种执行模式 |
| `agents/skill_evolution.py` | 659 | `create_skill_file`, `evolve_skill_file`, `record_skill_usage_judgments`, `load_skill_stats` | Skill 创建与演化的落盘引擎、版本快照（history）、来源证据（provenance）、使用率统计与陈旧归档/恢复 |
| `agents/online_skill_evolution.py` | 367 | `OnlineSkillCandidate`, `online_ingest` 等 | 根据多轮交互与用户纠偏，利用侧查询抽取候选 Skill 并决策 `add` / `merge` / `discard` |
| `agents/skill_candidates.py` | 181 | `stage_candidate`, `list_candidates`, `apply_candidate`, `rollback_skill` | 在线提案的隔离暂存区，支持人工审阅、显式发布与按快照回滚 |
| `agents/provenance_reader.py` | 54 | `load_recent_sources` | 增量、有界读取 append-only 的演化来源证据索引 |
| `agents/maintenance.py` | 42 | `cleanup_candidates`, `cleanup_state` | 预览优先的临时产物与候选垃圾清理，保留当前生效版本 |

### 3.7 评测与基础存储层

| 模块 | 行数 | 核心对象 / 函数 | 职责说明 |
| --- | ---: | --- | --- |
| `agents/eval_folding.py` | 463 | `load_cases`, `score_answer`, `summarize`, `main` | 针对会话折叠能力的成对基准评测脚本（配合 `data/` 下的多个评测集） |
| `agents/online_skill_eval.py` | 683 | `QueryBudget`, `evaluate_online_skill_evolution`, `format_online_skill_eval` | 在线 Skill 自进化的回放评测框架（分组切分、成对生成、模型调用预算控制） |
| `agents/storage.py` | 94 | `state_lock`, `atomic_write_text`, `write_json`, `append_jsonl` | 崩溃安全的底层文件原语：临时文件原子替换 + 协作文件锁 |

---

## 4. 原项目的核心痛点（为什么要抽离重构）

1. **`Agent` 上帝类过重**：`agents/agent.py` 高达 1,924 行，通过 5 重 Mixin 继承拼在一起，维护近 50 个实例字段，主循环逻辑被大量横切关注点淹没。
2. **双协议主循环高度重复**：`_chat_openai()`（134 行）与 `_chat_anthropic()`（119 行）各自重写了一整套 `while True` 循环、工具调用、预算判断与结果写回，本应由一个轻量的 `LLMClient` 适配层统一消息与响应结构。
3. **核心循环与外围设施强耦合**：循环内部直接调用终端 UI（`start_spinner`、`print_tool_result`、`print_cost`）、磁盘持久化（`_auto_save`）、Skills 后台任务、MCP 初始化等，导致想单独测试或复用 Agent Loop 非常困难。
4. **状态边界不够清晰**：配置、工具激活表、权限缓存、会话状态分布在类属性、模块全局变量与磁盘文件三处。

---

## 5. 从最简 Agent Loop 逐步演进的拆分视角

```mermaid
flowchart LR
    subgraph Minimal["Phase 0: 最简核心 (当前新项目起点)"]
        M1["LLM Client 适配 (统一响应结构)"]
        M2["Tool 注册与执行 (少量基础工具)"]
        M3["Agent Loop (while True: 调模型 -> 执行工具 -> 回写结果)"]
        M1 --> M3
        M2 --> M3
    end

    subgraph Next["后续按需增量叠加的独立模块"]
        E1["流式输出 & 事件回调 (解耦 CLI / Web)"]
        E2["权限拦截 & 危险确认中间件"]
        E3["上下文压缩 & 会话持久化"]
        E4["长期 Memory & Skills 机制"]
        E5["MCP 客户端 & SubAgent 派生"]
        E6["Skills 在线自进化 & 评测体系"]
    end

    Minimal --> E1 --> E2 --> E3 --> E4 --> E5 --> E6
```

**设计原则建议**：
- **单向依赖**：核心 `Agent` 只依赖抽象的 `LLM` 和 `ToolRegistry`，不直接 import 终端 UI 或 Web 层。
- **单一主循环**：协议差异（OpenAI vs Anthropic）只存在于最薄的一层 `llm.py` 里，主循环永远只写一遍。
- **先跑通闭环，再逐层加挂件**：后面每加一个能力（权限、压缩、记忆、Skills、MCP），尽量以独立模块或钩子（hook）接入，避免再次长回上帝类。
