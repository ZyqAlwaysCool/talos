"""领域错误码表与业务异常类型定义。"""

from __future__ import annotations

from typing import Any

# 通用错误码
COMMON_ERROR_REQUEST_PARSE_ERROR = -10001
COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR = -10002
COMMON_ERROR_JSON_PARSE_ERROR = -10003
COMMON_ERROR_SERVICE_INIT_FAILED = -10004
COMMON_ERROR_INTERNAL_ERROR = -50000

# 文件处理错误码
FILE_ERROR_TOO_LARGE = -10201
FILE_ERROR_PREPROCESS_FAILED = -10202
FILE_ERROR_INVALID_TYPE = -10203
FILE_ERROR_NOT_EXIST = -10205

# 数据库错误码
DB_ERROR_QUERY_FAILED = -10301
DB_ERROR_INSERT_FAILED = -10302
DB_ERROR_UPDATE_FAILED = -10303
DB_ERROR_DELETE_FAILED = -10304
DB_ERROR_SYSTEM_ERROR = -10305

# 鉴权错误码
AUTH_ERROR_AUTH_FAILED = -10401
AUTH_ERROR_LOGIN_FAILED = -10402
AUTH_ERROR_INVALID_TOKEN = -10403
AUTH_ERROR_VERIFY_TOKEN_FAILED = -10404
AUTH_ERROR_USER_ALREADY_EXISTS = -10405
AUTH_ERROR_REGISTER_FAILED = -10406

# 工作流与任务错误码
WORKFLOW_ERROR_EXECUTION_FAILED = -11000
TASK_ERROR_NOT_FOUND = 10001
TASK_ERROR_INVALID_TYPE = 10002
TASK_ERROR_CREATE_FAILED = 10003

_ERROR_MESSAGES: dict[int, str] = {
    COMMON_ERROR_REQUEST_PARSE_ERROR: "请求解析错误",
    COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR: "无效的请求参数",
    COMMON_ERROR_JSON_PARSE_ERROR: "JSON解析错误",
    COMMON_ERROR_SERVICE_INIT_FAILED: "服务初始化失败",
    COMMON_ERROR_INTERNAL_ERROR: "系统内部错误，请稍后重试",
    FILE_ERROR_TOO_LARGE: "文件过大",
    FILE_ERROR_PREPROCESS_FAILED: "文件预处理错误",
    FILE_ERROR_INVALID_TYPE: "不支持的文件类型",
    FILE_ERROR_NOT_EXIST: "文件不存在/已过期/已删除",
    DB_ERROR_QUERY_FAILED: "数据库查询失败",
    DB_ERROR_INSERT_FAILED: "数据库插入失败",
    DB_ERROR_UPDATE_FAILED: "数据库更新失败",
    DB_ERROR_DELETE_FAILED: "数据库删除失败",
    DB_ERROR_SYSTEM_ERROR: "数据库系统错误",
    AUTH_ERROR_AUTH_FAILED: "鉴权失败",
    AUTH_ERROR_LOGIN_FAILED: "登录失败",
    AUTH_ERROR_INVALID_TOKEN: "无效的token或已过期",
    AUTH_ERROR_VERIFY_TOKEN_FAILED: "token验证失败",
    AUTH_ERROR_USER_ALREADY_EXISTS: "用户已存在",
    AUTH_ERROR_REGISTER_FAILED: "注册失败",
    WORKFLOW_ERROR_EXECUTION_FAILED: "工作流执行失败",
    TASK_ERROR_NOT_FOUND: "任务不存在",
    TASK_ERROR_INVALID_TYPE: "无效的任务类型",
    TASK_ERROR_CREATE_FAILED: "创建任务失败",
}


def get_error_message(code: int) -> str:
    """获取错误码对应的提示文案。"""
    return _ERROR_MESSAGES.get(code, "未知错误")


class BusinessError(Exception):
    """携带稳定错误码与可选详情的业务异常。"""

    def __init__(
        self,
        code: int,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message or get_error_message(code)
        self.details: dict[str, Any] = details or {}
        super().__init__(self.message)


class NonRetryableError(Exception):
    """标记不可重试的任务执行失败。"""


def invalid_param_error(detail: str) -> BusinessError:
    """构造标准化的请求参数非法业务异常。"""
    base = get_error_message(COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR)
    return BusinessError(
        COMMON_ERROR_INVALID_REQUEST_PARAM_ERROR,
        f"{base}：{detail}",
    )
