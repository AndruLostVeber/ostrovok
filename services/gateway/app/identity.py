"""Непрозрачная идентификация браузера: user_id назначает только сервер."""
from contextvars import ContextVar
from fastapi import HTTPException

COOKIE = 'odin_user'
current_user = ContextVar('gateway_user',default=None)


def require_user():
    uid = current_user.get()
    if not uid:
        raise HTTPException(401,'Нужна анонимная cookie пользователя')
    return uid
