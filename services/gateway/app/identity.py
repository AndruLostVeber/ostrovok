"""Непрозрачная идентификация браузера: user_id назначает только сервер.

Анонимная cookie содержит user_id. После регистрации или входа cookie содержит
токен входа: id аккаунта браузеру не выдаётся, выход отзывает токен на сервере."""
import base64
import hashlib
import hmac
import re
import secrets
from contextvars import ContextVar
from fastapi import HTTPException

COOKIE = 'odin_user'
TOKEN_PREFIX = 't_'
TOKEN_DAYS = 180
current_user = ContextVar('gateway_user',default=None)
EMAIL = re.compile(r'^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$')
_SCRYPT = {'n':2**14,'r':8,'p':1}


def require_user():
    uid = current_user.get()
    if not uid:
        raise HTTPException(401,'Нужна анонимная cookie пользователя')
    return uid


def switch_identity(request,user_id,cookie=None):
    """Ответ выставит новую cookie: токен аккаунта или id нового анонима."""
    request.state.user_id = user_id
    request.state.cookie = cookie or user_id


def normalize_email(value):
    email = (value or '').strip().lower()
    if len(email)>254 or not EMAIL.match(email):
        raise HTTPException(422,'Проверьте email: нужен адрес вида name@example.ru')
    return email


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(),salt=salt,dklen=32,**_SCRYPT)
    encode = lambda raw: base64.b64encode(raw).decode()
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${encode(salt)}${encode(digest)}"


# Хэш для несуществующего email: время ответа не выдаёт, зарегистрирован ли адрес.
_DUMMY = hash_password(secrets.token_urlsafe(16))


def verify_password(password,stored):
    try:
        _,n,r,p,salt,digest = (stored or _DUMMY).split('$')
        actual = hashlib.scrypt(password.encode(),salt=base64.b64decode(salt),dklen=32,n=int(n),r=int(r),p=int(p))
    except (ValueError,TypeError):
        return False
    return stored is not None and hmac.compare_digest(actual,base64.b64decode(digest))


def new_token():
    return TOKEN_PREFIX+secrets.token_urlsafe(32)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()
