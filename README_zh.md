# Talos

[English](README.md)

> **Talos**（塔洛斯）是希腊神话中的青铜巨人，由匠神赫淮斯托斯铸造，日复一日巡视克里特海岸，忠实地执行守护使命。他是神话中最早的“自动化造物”——一个无需休息、不知疲倦的执行者。
>
> 本项目以此为名，正是借喻这一意象：**像铸造塔洛斯一样，快速生成一个结构完整、可稳定运行的 AI Agent 后端服务。** 你定义 Agent 的行为边界，Talos 负责生成 V2 基础设施——基于 PostgreSQL 16 的事务队列、实时思维链 SSE、统一受控并发、架构红线门禁与双平台容器打包。

AI Agent 项目脚手架 — 快速生成基于 **PostgreSQL 16 + Procrastinate 3.x + FastAPI + pydantic-ai & pydantic-graph** 的清洁架构 AI Agent 后端服务。

## 前置要求

- Python 3.11+
- [uv](https://docs.astral.sh/uv/getting-started/installation/)（Python 包管理器）
- PostgreSQL 16（或 Docker / Docker Compose）

## 安装

```bash
# 从 GitHub 直接安装（推荐）
uv tool install git+https://github.com/ZyqAlwaysCool/talos.git

# 或克隆后本地安装
git clone https://github.com/ZyqAlwaysCool/talos.git
cd talos
uv tool install .
```

安装后 `talos` 命令全局可用：

```bash
talos --help
```

## 快速开始

```bash
# 0. 更新工具（uv tool 安装方式）
uv tool upgrade talos

# 1. 交互式创建新项目（也可加 --yes 按默认值非交互生成）
talos new my-first-agent

# 2. 进入项目并安装依赖
cd my-first-agent
uv sync

# 3. 修改 .env.local 中的 PostgreSQL / LLM 连接信息
#    （如已通过 CLI 配置 LLM，则 .env.local 已自动生成，可跳过此步）
cp .env.example .env.local

# 4. 自动建库、执行迁移并启动 API + Worker
./scripts/start.sh

# 5. 健康检查、能力目录发现与示例任务验证
curl http://127.0.0.1:19999/health
curl http://127.0.0.1:19999/agents/catalog

curl -X POST http://127.0.0.1:19999/agents/task/create \
  -H "Content-Type: application/json" \
  -d '{"task_type": "text_processor", "metadata": {"text": "人工智能正在重塑软件工程开发方式。"}}'

curl "http://127.0.0.1:19999/agents/task/query?task_id=<返回的 task_id>"

# 6. 优雅停止服务
./scripts/stop.sh
```

## 交互式 CLI

```
$ talos new my-agent

  选择项目模板:
    Minimal  — PostgreSQL 16 + Procrastinate 队列 + 思维链 SSE + 确定性示例
  ❯ Standard — Minimal + pydantic-ai & pydantic-graph + StepTracer 思考流（推荐）
    Full     — Standard + RAG 知识库客户端 + Word/Excel 文档解析 + Auth 认证

  选择 LLM Provider:
    OpenAI 兼容网关 (Qwen / DeepSeek / OpenAI / vLLM)
    自定义 OpenAI 兼容端点
  ❯ 跳过，稍后手动配置 .env.local

  是否默认启用认证模块? (y/N)
  是否默认开启思维链 SSE 流式推送? (Y/n)
  PostgreSQL 数据库名: (my_agent)
  API 服务端口: (19999)
  Worker 逻辑队列配置 (name:concurrency,...): (interactive:8,batch:4)
```

同时支持非交互参数模式，便于脚本与 CI 自动化调用：

```bash
talos new my-agent --template standard --port 19999 --queues interactive:8,batch:4 --yes
```

## 模板说明

| 模板 | 包含内容 | 适用场景 |
|------|----------|----------|
| **Minimal** | PostgreSQL 16 + Procrastinate 3.x + Alembic（支持自动建库）+ 思维链 SSE + 任务管理路由 + 本地存储 + 双平台容器配置 + 架构门禁 + 纯确定性 `text_processor` 示例 | 快速原型、确定性规则型异步任务 |
| **Standard** | Minimal + `pydantic-ai-slim[openai]` + `pydantic-graph`（`GraphBuilder`）+ `StepTracer` 思考流 + 提示词模板 | 通用 LLM / ReAct / DAG 智能体服务 |
| **Full** | Standard + 外部 RAG 检索客户端（单库并发 / 跨库联合）+ Word/Excel 文档解析 + Token 鉴权（`/auth/*`） | 生产级多智能体平台 |

## 生成项目结构（V2）

```
my-agent/
├── main.py                           # FastAPI HTTP/SSE 启动入口
├── worker_main.py                    # Procrastinate 多逻辑队列 Worker 入口
├── alembic.ini                       # Alembic 数据库迁移配置
├── AGENTS.md                         # 仓库地图与工程规范契约
├── Dockerfile / Dockerfile.arm64     # 对称双平台纯 wheel 镜像（内置 TZ=Asia/Shanghai）
├── docker-compose.yml                # 极简 3 容器拓扑（amd64）
├── docker-compose.arm64.yml          # 极简 3 容器拓扑（arm64）
├── scripts/
│   ├── start.sh                      # 非 Docker 迁移与 API/Worker 一键启动
│   ├── stop.sh                       # 优雅 SIGTERM 停机脚本
│   └── build.sh                      # 双平台构建 + 临时容器 /health 自测 + 离线 tar 导出
├── migrations/                       # Alembic 业务表与 Procrastinate 队列表迁移
├── domain/                           # 纯领域模型、错误码与端口协议（零外层依赖）
├── infrastructure/                   # 配置、受控并发（run_bounded/run_blocking）、按天轮转日志
│   ├── database/                     # psycopg3 连接池、自动建库引导、任务/检查点/鉴权仓储
│   ├── queue/                        # Procrastinate 运行时、多队列 Worker、周期巡检清理
│   ├── streaming/                    # PG 思维链微批存储与单连接 LISTEN/NOTIFY 扇出
│   ├── storage/                      # 本地文件存储（防越权路径校验 + 0=不限制大小）
│   └── ai/                           # （Standard/Full）LLMClient、StepTracer、提示词、RAG、文档解析
├── application/                      # AgentRegistry、CatalogService、TaskService、TaskRunner、ThinkingStreamService、AuthService
├── api/                              # 薄路由层（/health、/agents/catalog*、/agents/task/*、/agents/thinking/stream、/auth/*）
├── agent/                            # 隔离的业务域目录
│   ├── __init__.py                   # register_all_agents(registry) 统一注册入口
│   └── text_processor/               # 示例业务域模板（__init__.py、schemas.py、graph.py）
├── prompts/                          # （Standard/Full）按业务域组织的提示词模板
└── tests/
    ├── contract/                     # 全层依赖矩阵、并发/复杂度、能力目录契约与容器对称性门禁
    └── unit/test_text_processor.py   # 开箱即用的离线单元测试
```

## 添加新 Agent

在已有 V2 项目中一键生成符合固定域拓扑的 `agent/<name>/` 骨架（含 `__init__.py`、`schemas.py`、`graph.py`、提示词与单元测试）：

```bash
talos create agent invoice-review

# 或非交互指定类型、队列与能力说明：
talos create agent invoice-review --type workflow --queue batch --description "审核报销发票抬头、税号与明细金额。"
```

然后在 `agent/__init__.py` 的 `register_all_agents` 中追加两行注册即可生效：

```python
from agent.invoice_review import register_invoice_review_agent
register_invoice_review_agent(registry)
```

## Docker 部署与离线打包

```bash
# Docker Compose 一键部署（amd64）
cp .env.docker.example .env.docker
docker compose --env-file .env.docker up -d

# ARM64 环境部署
docker compose --env-file .env.docker -f docker-compose.arm64.yml up -d

# 构建镜像 + 自动拉起临时容器验证 /health 与 Worker + 导出自包含离线交付目录 dist/<bundle_dir>/
./scripts/build.sh --platform amd64 --tag v1.0.0 --pg bundled
./scripts/build.sh --platform arm64 --tag v1.0.0-arm64 --pg external
```

## 日志

按天带日期命名轮转输出至 `logs/` 目录（容器内默认 `TZ=Asia/Shanghai` 北京时间）：

```bash
tail -f logs/app_api_$(date +%F).log
tail -f logs/app_worker_$(date +%F).log
```

## 开发

```bash
git clone https://github.com/ZyqAlwaysCool/talos.git
cd talos
uv sync
uv run ruff check src tests
uv run pyright
uv run pytest tests/ -v
```
