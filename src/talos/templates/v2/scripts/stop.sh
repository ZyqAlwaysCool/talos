#!/usr/bin/env bash
# 非 Docker 化服务停止脚本：优雅发送 SIGTERM 等待退出，超时后兜底 SIGKILL。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
RUN_DIR="${PROJECT_ROOT}/.run"

STOP_API=true
STOP_WORKER=true
TIMEOUT=15
FORCE=false

usage() {
  cat <<'EOF'
用法: ./scripts/stop.sh [选项]

停止非 Docker 化运行的 API 与 Worker 进程（默认先停 Worker 再停 API）。

选项:
  --api-only          仅停止 API 服务
  --worker-only       仅停止 Worker 服务
  --timeout <sec>     优雅停机等待秒数，超时后发送 SIGKILL（默认: 15）
  --force             跳过优雅停机，直接发送 SIGKILL
  -h, --help          显示帮助信息

示例:
  ./scripts/stop.sh
  ./scripts/stop.sh --worker-only --timeout 30
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --api-only)
      STOP_API=true
      STOP_WORKER=false
      shift
      ;;
    --worker-only)
      STOP_API=false
      STOP_WORKER=true
      shift
      ;;
    --timeout)
      [[ $# -ge 2 ]] || { echo "[ERROR] --timeout 需要指定秒数" >&2; exit 2; }
      TIMEOUT="$2"
      shift 2
      ;;
    --force)
      FORCE=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

stop_service() {
  local name="$1"
  local pid_file="${RUN_DIR}/${name}.pid"

  if [[ ! -f "${pid_file}" ]]; then
    echo "[INFO] ${name} 未运行（未找到 ${pid_file}）"
    return 0
  fi

  local pid
  pid="$(tr -d '[:space:]' < "${pid_file}")"
  if [[ -z "${pid}" ]] || ! kill -0 "${pid}" 2>/dev/null; then
    echo "[INFO] ${name} 进程已不存在，清理残留 PID 文件"
    rm -f "${pid_file}"
    return 0
  fi

  if [[ "${FORCE}" == true ]]; then
    echo "[WARN] 正在强制终止 ${name} (PID=${pid})..."
    kill -KILL "${pid}" 2>/dev/null || true
    rm -f "${pid_file}"
    echo "[OK] ${name} 已强制停止"
    return 0
  fi

  echo "[INFO] 正在优雅停止 ${name} (PID=${pid})..."
  kill -TERM "${pid}" 2>/dev/null || true

  local elapsed=0
  while (( elapsed < TIMEOUT )); do
    if ! kill -0 "${pid}" 2>/dev/null; then
      rm -f "${pid_file}"
      echo "[OK] ${name} 已优雅停止"
      return 0
    fi
    sleep 1
    elapsed=$((elapsed + 1))
  done

  echo "[WARN] ${name} (PID=${pid}) 在 ${TIMEOUT}s 内未退出，执行强制终止 (SIGKILL)..."
  kill -KILL "${pid}" 2>/dev/null || true
  rm -f "${pid_file}"
  echo "[OK] ${name} 已强制停止"
}

if [[ "${STOP_WORKER}" == true ]]; then
  stop_service "worker"
fi
if [[ "${STOP_API}" == true ]]; then
  stop_service "api"
fi
