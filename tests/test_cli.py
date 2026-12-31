"""Talos V2 CLI 与模板生成器测试套件。"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

# 将 talos 包加入 path
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

_FORBIDDEN_BUSINESS_PATTERNS = [
    re.compile(r"\bgat\b", re.IGNORECASE),
    re.compile(r"gat[-_]agents", re.IGNORECASE),
    re.compile(r"\btravel\b", re.IGNORECASE),
    re.compile(r"economic_review|economic_summary", re.IGNORECASE),
    re.compile(r"\bprocurement\b", re.IGNORECASE),
    re.compile(r"\boss_gat\b", re.IGNORECASE),
    re.compile(r"10\.10\.\d+\.\d+|internal\s+ca", re.IGNORECASE),
    re.compile(r"\bpocketflow\b|\bcoze\b|\bdify\b", re.IGNORECASE),
]


def _assert_generated_project_clean(project_dir: Path) -> None:
    """校验生成项目的全部 Python 语法、Bash 语法、零业务词残留及自带架构门禁。"""
    for py_file in sorted(project_dir.rglob("*.py")):
        ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))

    for sh_file in sorted((project_dir / "scripts").glob("*.sh")):
        assert os.access(sh_file, os.X_OK), f"脚本缺少可执行权限: {sh_file}"
        res = subprocess.run(["bash", "-n", str(sh_file)], capture_output=True, text=True)
        assert res.returncode == 0, f"脚本语法错误 {sh_file}: {res.stderr}"

    # 扫描所有源码、配置与文档确保无业务词或内网地址残留
    scan_suffixes = {".py", ".yml", ".yaml", ".toml", ".md", ".sh", ".example"}
    for path in sorted(project_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in scan_suffixes and not path.name.startswith(("Dockerfile", ".env")):
            continue
        # test_architecture_gates.py 自身包含禁用包名常量列表（如 pocketflow），跳过禁用词检查
        if path.name == "test_architecture_gates.py":
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in _FORBIDDEN_BUSINESS_PATTERNS:
            match = pattern.search(text)
            assert match is None, (
                f"文件 {path.relative_to(project_dir)} 存在残留词 '{match.group(0)}'"
            )

    # 直接运行生成工程自带的架构门禁测试
    gate_test = project_dir / "tests" / "contract" / "test_architecture_gates.py"
    gate_res = subprocess.run(
        [sys.executable, "-m", "pytest", str(gate_test), "-q"],
        capture_output=True,
        text=True,
        cwd=str(project_dir),
    )
    assert gate_res.returncode == 0, (
        f"生成项目自带架构门禁失败:\n{gate_res.stdout}\n{gate_res.stderr}"
    )


def test_cli_help() -> None:
    """talos --help 与子命令帮助正常输出。"""
    result = subprocess.run(
        ["uv", "run", "talos", "--help"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0
    assert "new" in result.stdout
    assert "create" in result.stdout

    sub = subprocess.run(
        ["uv", "run", "talos", "create", "agent", "--help"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert sub.returncode == 0
    assert "NAME" in sub.stdout


def test_cli_new_noninteractive_and_create_agent(tmp_path: Path) -> None:
    """非交互 CLI `talos new --yes` 与 `talos create agent` 端到端验证。"""
    res = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(REPO_ROOT),
            "talos",
            "new",
            "demo-agent",
            "--template",
            "full",
            "--port",
            "18080",
            "--queues",
            "interactive:6,batch:2",
            "--yes",
        ],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    assert res.returncode == 0, f"talos new 失败: {res.stdout}\n{res.stderr}"
    project_dir = tmp_path / "demo-agent"
    assert project_dir.is_dir()

    create_res = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(REPO_ROOT),
            "talos",
            "create",
            "agent",
            "invoice-review",
            "--type",
            "workflow",
            "--queue",
            "batch",
            "--description",
            "审核报销发票抬头、税号与明细金额是否符合财务规范。",
        ],
        capture_output=True,
        text=True,
        cwd=str(project_dir),
    )
    assert create_res.returncode == 0, (
        f"talos create agent 失败: {create_res.stdout}\n{create_res.stderr}"
    )
    invoice_init = project_dir / "agent" / "invoice_review" / "__init__.py"
    assert invoice_init.is_file()
    invoice_init_text = invoice_init.read_text(encoding="utf-8")
    assert "审核报销发票抬头、税号与明细金额是否符合财务规范。" in invoice_init_text
    assert "input_schema=InvoiceReviewTaskMetadata" in invoice_init_text
    assert "output_schema=InvoiceReviewResult" in invoice_init_text
    assert (project_dir / "agent" / "invoice_review" / "schemas.py").is_file()
    assert (project_dir / "agent" / "invoice_review" / "graph.py").is_file()
    assert (project_dir / "prompts" / "invoice_review" / "default.md").is_file()
    assert (project_dir / "tests" / "unit" / "test_invoice_review.py").is_file()

    _assert_generated_project_clean(project_dir)


def test_project_generator_invalid_template(tmp_path: Path) -> None:
    """非法模板名称应报错退出。"""
    from talos.generators.project import generate_project

    original_cwd = Path.cwd()
    try:
        os.chdir(tmp_path)
        with pytest.raises(SystemExit):
            generate_project({"project_name": "bad-proj", "template": "nonexistent"})
    finally:
        os.chdir(original_cwd)


def test_generate_minimal_project(tmp_path: Path) -> None:
    """生成 Minimal 模板：单 PG 底座、无 AI/RAG/Auth 冗余模块且通过架构门禁。"""
    from talos.generators.project import generate_project

    original_cwd = Path.cwd()
    try:
        os.chdir(tmp_path)
        generate_project(
            {
                "project_name": "my-minimal-agent",
                "template": "minimal",
                "auth_enabled": False,
                "pg_db_name": "my_minimal_db",
                "server_port": 18888,
                "worker_queues": "interactive:4,batch:2",
            }
        )
        project_dir = tmp_path / "my-minimal-agent"
        assert (project_dir / "main.py").is_file()
        assert (project_dir / "worker_main.py").is_file()
        assert (project_dir / "alembic.ini").is_file()
        assert (project_dir / "AGENTS.md").is_file()
        assert (project_dir / "Dockerfile").is_file()
        assert (project_dir / "Dockerfile.arm64").is_file()
        assert (project_dir / ".dockerignore").is_file()
        assert (project_dir / "docker-compose.yml").is_file()
        assert (project_dir / "docker-compose.arm64.yml").is_file()
        assert (project_dir / "docker-compose.external-pg.yml").is_file()
        assert (project_dir / "docker-compose.external-pg.arm64.yml").is_file()
        assert (project_dir / "tests" / "unit" / "test_concurrency.py").is_file()
        assert (project_dir / "migrations" / "versions" / "0001_initial_schema.py").is_file()
        assert (project_dir / "domain" / "ports.py").is_file()
        assert (project_dir / "infrastructure" / "concurrency.py").is_file()
        assert (project_dir / "infrastructure" / "database" / "bootstrap.py").is_file()
        assert (project_dir / "infrastructure" / "queue" / "procrastinate_app.py").is_file()
        assert (project_dir / "infrastructure" / "streaming" / "pg_event_store.py").is_file()
        assert (project_dir / "application" / "catalog_service.py").is_file()
        assert (project_dir / "api" / "routers" / "catalog.py").is_file()
        assert (project_dir / "tests" / "contract" / "test_agent_catalog_contract.py").is_file()
        assert (project_dir / "agent" / "text_processor" / "graph.py").is_file()

        agents_md = (project_dir / "AGENTS.md").read_text(encoding="utf-8")
        assert "Agent Capability & Upstream Discovery Contract" in agents_md
        assert "/agents/catalog" in agents_md

        example_init = (project_dir / "agent" / "text_processor" / "__init__.py").read_text(
            encoding="utf-8"
        )
        assert "input_schema=TextProcessorTaskMetadata" in example_init
        assert "output_schema=TextProcessorResult" in example_init

        # Minimal 且未开鉴权时，不含 AI / RAG / Auth 模块
        assert not (project_dir / "infrastructure" / "ai").exists()
        assert not (project_dir / "prompts").exists()
        assert not (project_dir / "api" / "routers" / "auth.py").exists()
        assert not (project_dir / "core").exists()
        assert not (project_dir / "agents").exists()

        pyproject = (project_dir / "pyproject.toml").read_text(encoding="utf-8")
        assert 'name = "my_minimal_agent"' in pyproject
        assert "procrastinate" in pyproject
        assert "pydantic-ai" not in pyproject

        env_example = (project_dir / ".env.example").read_text(encoding="utf-8")
        assert "SERVER_PORT=18888" in env_example
        assert "PG_DB=my_minimal_db" in env_example
        assert "WORKER_QUEUES=interactive:4,batch:2" in env_example

        compose = (project_dir / "docker-compose.yml").read_text(encoding="utf-8")
        assert "my-minimal-agent-api:" in compose
        assert "${API_PORT:-18888}:18888" in compose
        assert "env_file: .env.docker" in compose
        assert "PG_HOST: postgres" not in compose

        _assert_generated_project_clean(project_dir)
    finally:
        os.chdir(original_cwd)


def test_generate_standard_project_with_env_local(tmp_path: Path) -> None:
    """生成 Standard 模板：含 pydantic-ai/graph + StepTracer，且支持自动生成 .env.local。"""
    from talos.generators.project import generate_project

    original_cwd = Path.cwd()
    try:
        os.chdir(tmp_path)
        generate_project(
            {
                "project_name": "std-agent",
                "template": "standard",
                "auth_enabled": False,
                "llm_provider": "openai",
                "llm_configured": True,
                "llm_base_url": "https://api.example.com/v1",
                "llm_api_key": "sk-test-123",
                "llm_model_name": "qwen3-max",
                "pg_db_name": "std_agent_db",
                "server_port": 19999,
            }
        )
        project_dir = tmp_path / "std-agent"
        assert (project_dir / "infrastructure" / "ai" / "llm.py").is_file()
        assert (project_dir / "infrastructure" / "ai" / "prompt.py").is_file()
        assert (project_dir / "infrastructure" / "ai" / "trace.py").is_file()
        assert (project_dir / "prompts" / "text_processor" / "default.md").is_file()
        assert not (project_dir / "infrastructure" / "ai" / "rag.py").exists()
        assert not (project_dir / "infrastructure" / "ai" / "docs.py").exists()
        assert not (project_dir / "api" / "routers" / "auth.py").exists()

        env_local = (project_dir / ".env.local").read_text(encoding="utf-8")
        assert "PG_DB=std_agent_db" in env_local
        assert "LLM_BASE_URL=https://api.example.com/v1" in env_local
        assert "LLM_API_KEY=sk-test-123" in env_local
        assert "LLM_MODEL=qwen3-max" in env_local

        _assert_generated_project_clean(project_dir)
    finally:
        os.chdir(original_cwd)


def test_generate_full_project_and_duplicate_agent_guard(tmp_path: Path) -> None:
    """生成 Full 模板（含 RAG/Docs/Auth）并验证 create agent 幂等防重保护。"""
    from talos.generators.agent import generate_agent
    from talos.generators.project import generate_project

    original_cwd = Path.cwd()
    try:
        os.chdir(tmp_path)
        generate_project(
            {
                "project_name": "full-agent",
                "template": "full",
                "auth_enabled": True,
                "pg_db_name": "full_agent_db",
                "server_port": 19999,
            }
        )
        project_dir = tmp_path / "full-agent"
        assert (project_dir / "infrastructure" / "ai" / "rag.py").is_file()
        assert (project_dir / "infrastructure" / "ai" / "docs.py").is_file()
        assert (project_dir / "api" / "routers" / "auth.py").is_file()
        assert (project_dir / "application" / "auth_service.py").is_file()
        assert (project_dir / "infrastructure" / "database" / "auth_repo.py").is_file()

        os.chdir(project_dir)
        generate_agent("doc_auditor", agent_type="simple", queue_name="interactive")
        assert (project_dir / "agent" / "doc_auditor" / "graph.py").is_file()
        with pytest.raises(SystemExit):
            generate_agent("doc_auditor", agent_type="simple")

        _assert_generated_project_clean(project_dir)
    finally:
        os.chdir(original_cwd)


def test_generate_agent_inside_minimal_project(tmp_path: Path) -> None:
    """在 Minimal 项目中生成新 Agent 时自动适配纯确定性骨架（不导入 infrastructure.ai）。"""
    from talos.generators.agent import generate_agent
    from talos.generators.project import generate_project

    original_cwd = Path.cwd()
    try:
        os.chdir(tmp_path)
        generate_project({"project_name": "min-proj", "template": "minimal"})
        project_dir = tmp_path / "min-proj"
        os.chdir(project_dir)
        generate_agent("rule-checker", agent_type="workflow", queue_name="batch")
        graph_text = (project_dir / "agent" / "rule_checker" / "graph.py").read_text(
            encoding="utf-8"
        )
        assert "infrastructure.ai" not in graph_text
        assert "def run_rule_checker" in graph_text
        init_text = (project_dir / "agent" / "rule_checker" / "__init__.py").read_text(
            encoding="utf-8"
        )
        assert "TODO:" in init_text
        assert "input_schema=RuleCheckerTaskMetadata" in init_text
        assert "output_schema=RuleCheckerResult" in init_text
        _assert_generated_project_clean(project_dir)
    finally:
        os.chdir(original_cwd)
