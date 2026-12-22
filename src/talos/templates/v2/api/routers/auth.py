"""兼容 V1 `/auth/*` 的用户认证路由。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from api.deps import get_container, get_trace_id
from api.schemas import BaseResponse
from domain.errors import (
    AUTH_ERROR_AUTH_FAILED,
    AUTH_ERROR_INVALID_TOKEN,
    AUTH_ERROR_REGISTER_FAILED,
    get_error_message,
)

auth_router = APIRouter(prefix="/auth", tags=["auth"])
_bearer_scheme = HTTPBearer(auto_error=False)


class LoginRequest(BaseModel):
    username: str = Field(..., description="用户名")
    password: str = Field(..., description="密码")


class RegisterRequest(BaseModel):
    business_name: str = Field(..., description="业务名称")


@auth_router.post("/login", response_model=BaseResponse)
async def login(request: Request, payload: LoginRequest) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    token_response = await container.auth_service.authenticate(
        payload.username, payload.password
    )
    if token_response is None:
        return BaseResponse.error(
            AUTH_ERROR_AUTH_FAILED,
            get_error_message(AUTH_ERROR_AUTH_FAILED),
            trace_id=trace_id,
        )
    return BaseResponse.success(
        token_response.model_dump(mode="json"), trace_id=trace_id
    )


@auth_router.post("/verify", response_model=BaseResponse)
async def verify_token(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    token = credentials.credentials.strip() if credentials is not None else ""
    if not token:
        return BaseResponse.error(
            AUTH_ERROR_INVALID_TOKEN,
            get_error_message(AUTH_ERROR_INVALID_TOKEN),
            trace_id=trace_id,
        )
    payload = container.auth_service.verify_token(token)
    if payload is None:
        return BaseResponse.error(
            AUTH_ERROR_INVALID_TOKEN,
            get_error_message(AUTH_ERROR_INVALID_TOKEN),
            trace_id=trace_id,
        )
    data: dict[str, Any] = {
        "valid": True,
        "user_id": payload.user_id,
        "username": payload.username,
        "permissions": payload.permissions,
        "expires_at": payload.exp,
    }
    return BaseResponse.success(data, trace_id=trace_id)


@auth_router.post("/register", response_model=BaseResponse)
async def register(request: Request, payload: RegisterRequest) -> BaseResponse:
    trace_id = get_trace_id(request)
    container = get_container(request)
    user, password, error_code = await container.auth_service.register(
        payload.business_name
    )
    if error_code is not None:
        return BaseResponse.error(
            error_code, get_error_message(error_code), trace_id=trace_id
        )
    if user is None or password is None:
        return BaseResponse.error(
            AUTH_ERROR_REGISTER_FAILED,
            get_error_message(AUTH_ERROR_REGISTER_FAILED),
            trace_id=trace_id,
        )
    data: dict[str, Any] = {
        "user_id": user.user_id,
        "username": user.username,
        "password": password,
        "created_at": user.created_at.isoformat(),
        "permissions": ["*"],
    }
    return BaseResponse.success(data, trace_id=trace_id)
