"""Opaque browser identity. The client never chooses a server user id."""
from contextvars import ContextVar
from fastapi import HTTPException

COOKIE = 'odin_user'
current_user = ContextVar('gateway_user',default=None)


def require_user():
    uid = current_user.get()
    if not uid:
        raise HTTPException(401,'Нужна анонимная cookie пользователя')
    return uid
