"""Внешний REST/SSE/MCP. Все изменения состояния проходят run_turn."""
import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from typing import Literal
from fastapi import FastAPI,Header,HTTPException,Request
from fastapi.responses import JSONResponse,StreamingResponse
from pydantic import BaseModel,ConfigDict,Field
from common.logging import configure
from common.sanitize import clean_tree
from app.store import STORE
from app.turns import run_turn,session as _session,last_llm_mode
from app import outbox,neighbors
from app.identity import (COOKIE,TOKEN_DAYS,TOKEN_PREFIX,current_user,require_user,switch_identity,
    normalize_email,hash_password,verify_password)
from common.grpc import call_context
from app.mcp_server import mcp
configure()
mcp_app = mcp.http_app(path='/mcp',stateless_http=True)


@asynccontextmanager
async def lifespan(app):
    async with mcp_app.lifespan(app):
        task = asyncio.create_task(outbox.worker(STORE))
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)


app = FastAPI(title='gateway',version='0.3.0',lifespan=lifespan)


@app.middleware('http')
async def anonymous_identity(request,call_next):
    if not (request.url.path.startswith('/api/') or request.url.path.startswith('/mcp')):
        return await call_next(request)
    raw = request.cookies.get(COOKIE) or ''
    uid = None
    if 0<len(raw)<=100:
        uid = STORE.user_by_token(raw) if raw.startswith(TOKEN_PREFIX) else raw if STORE.anonymous_exists(raw) else None
    if uid is None:
        switch_identity(request,STORE.new_user())
    else:
        request.state.user_id,request.state.cookie = uid,raw
    token = current_user.set(request.state.user_id)
    try:
        response = await call_next(request)
    finally:
        current_user.reset(token)
    if request.state.cookie!=raw:
        account = request.state.cookie.startswith(TOKEN_PREFIX)
        response.set_cookie(COOKIE,request.state.cookie,httponly=True,samesite='lax',
            secure=request.url.scheme=='https',max_age=TOKEN_DAYS*86400 if account else 31536000,path='/')
    return response


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=3,max_length=254)
    password: str = Field(min_length=8,max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=3,max_length=254)
    password: str = Field(min_length=1,max_length=128)


async def me_view(uid):
    email = STORE.account_email(uid)
    try:
        with call_context('',uuid.uuid4().hex,uid,remaining=1):
            profile = await neighbors.profile(uid)
    except Exception:
        profile = None  # Память недоступна: аккаунт работает, профиль покажем позже.
    return {'registered':email is not None,'email':email,'profile':profile}


@app.get('/api/me')
async def me():
    return await me_view(require_user())


@app.post('/api/auth/register')
async def register(body:RegisterRequest,request:Request):
    uid = require_user()
    email = normalize_email(body.email)
    password_hash = await asyncio.to_thread(hash_password,body.password)
    # Аноним становится аккаунтом на месте: поездки и память уже записаны под этим user_id.
    async with STORE.user_lock(uid,exclusive=True):
        if not STORE.user_exists(uid):
            raise HTTPException(404,'пользователь не найден')
        if STORE.account_email(uid) is not None:
            raise HTTPException(409,'Вы уже вошли в аккаунт')
        if not STORE.register(uid,email,password_hash):
            raise HTTPException(409,'Этот email уже зарегистрирован. Войдите в аккаунт.')
        switch_identity(request,uid,STORE.issue_token(uid))
    return await me_view(uid)


@app.post('/api/auth/login')
async def login(body:LoginRequest,request:Request):
    current = require_user()
    email = normalize_email(body.email)
    if STORE.login_blocked(email):
        raise HTTPException(429,'Слишком много попыток входа. Подождите 15 минут.')
    account = STORE.account_by_email(email)
    if not await asyncio.to_thread(verify_password,body.password,account[1] if account else None):
        STORE.login_failed(email)
        raise HTTPException(401,'Неверный email или пароль')
    dst = account[0]
    moved = 0
    if current!=dst and STORE.account_email(current) is None:
        # Порядок как в памяти: сначала аноним, затем аккаунт. Shared-блокировка аккаунта
        # не даёт параллельному «Забыть меня» удалить его посреди переноса.
        async with STORE.user_lock(current,exclusive=True), STORE.user_lock(dst):
            if not STORE.user_exists(dst):
                raise HTTPException(401,'Неверный email или пароль')
            if STORE.has_sessions(current):
                try:
                    with call_context('',uuid.uuid4().hex,dst,remaining=3):
                        await neighbors.merge(current,dst)
                except Exception:
                    raise HTTPException(503,'Память временно недоступна. Повторите вход: поездки этого браузера сохранены.')
            if STORE.user_exists(current):
                moved = STORE.merge_user(current,dst)
    raw = request.cookies.get(COOKIE) or ''
    if raw.startswith(TOKEN_PREFIX):
        STORE.revoke_token(raw)  # Смена аккаунта в браузере закрывает прежний вход.
    switch_identity(request,dst,STORE.issue_token(dst))
    return {**await me_view(dst),'merged_sessions':moved}


@app.post('/api/auth/logout')
async def logout(request:Request):
    raw = request.cookies.get(COOKIE) or ''
    if not raw.startswith(TOKEN_PREFIX):
        return await me_view(require_user())  # Аноним уже «вышел»: его поездки не сбрасываем.
    STORE.revoke_token(raw)
    switch_identity(request,STORE.new_user())
    return {'registered':False,'email':None,'profile':{}}


class ShareRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    trip: str = Field(min_length=1,max_length=100)
    bundle: str = Field(min_length=1,max_length=200)


@app.post('/api/sessions/share')
async def share_basket(body:ShareRequest,idempotency_key:str | None=Header(None)):
    uid = require_user()
    if not idempotency_key or len(idempotency_key)>200:
        raise HTTPException(422,'нужен Idempotency-Key длиной до 200 символов')
    async with STORE.user_lock(uid):
        if not STORE.user_exists(uid):
            raise HTTPException(404,'пользователь не найден')
        sid = 's_'+uuid.uuid5(uuid.NAMESPACE_URL,'odin-share:'+uid+':'+idempotency_key).hex
        s = STORE.copy_basket(body.trip,body.bundle,uid,sid=sid)
        if s is None:
            raise HTTPException(404,'готовая корзина не найдена')
        return clean_tree({'session_id':s['id'],'state':s['state'],'version':s['version'],'messages':[],'trace':[]})


@app.delete('/api/me')
async def forget_me(request:Request):
    uid = require_user()
    async with STORE.user_lock(uid,exclusive=True):
        if STORE.user_exists(uid):
            try:
                with call_context('',uuid.uuid4().hex,uid,remaining=3):
                    await neighbors.forget(uid)
            except Exception:
                raise HTTPException(503,'Память временно недоступна. Повторите удаление.')
            STORE.forget_user(uid)
        switch_identity(request,STORE.new_user())
    return {'forgotten':True}



class UserMessageRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(min_length=1,max_length=2000)
    user_name: str | None = Field(None,max_length=100)


class Action(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['answer_question','skip_question','select_destination','select_bundle','update_brief','reset']
    question_id: str | None = None
    option_ids: list[str] | None = None
    free_text: str | None = Field(None,max_length=500)
    destination_id: str | None = None
    bundle_id: str | None = None
    patch: dict | None = None
    version: int | None = Field(None,ge=0)
    user_name: str | None = Field(None,max_length=100)


class AddToCartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bundle_id: str
    version: int | None = None


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_name: str = Field(min_length=1,max_length=100)
    payment_method: Literal['mock_card']
    version: int | None = None


class PostPurchaseRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal['early_checkin','change_dates','add_transfer']
    comment: str = Field('',max_length=500)


def reply(response,created=False):
    return JSONResponse(clean_tree(response['body']),status_code=201 if created and response['status']==200 else response['status'])


@app.get('/health')
def health():
    STORE.ping()
    return {'status':'ok'}


@app.get('/api/meta')
def meta():
    from app.turns import AGENT_MODE
    return {'agent_mode':AGENT_MODE,'llm_mode':last_llm_mode['value'],
        'data_notice':'Отели OSM, цены и наличие — демо. Перелёты и трансферы синтетические. Оплата имитируется.'}


@app.get('/api/sessions')
def list_sessions():
    # Меню поездок на любом устройстве аккаунта; для анонима — поездки этого браузера.
    return {'sessions':clean_tree(STORE.list_sessions(require_user()))}


@app.post('/api/sessions')
async def create_session(idempotency_key: str | None = Header(None)):
    key = idempotency_key or str(uuid.uuid4())
    if not key or len(key)>200:
        raise HTTPException(422,'неверный Idempotency-Key')
    uid = require_user()
    sid = 's_'+uuid.uuid5(uuid.NAMESPACE_URL,'odin-session:'+uid+':'+key).hex
    async with STORE.user_lock(uid):
        if not STORE.user_exists(uid):
            raise HTTPException(404,'пользователь не найден')
        STORE.new_session(sid,user_id=uid)
    return reply(await run_turn(sid,{'kind':'start'},key),created=True)


@app.get('/api/sessions/{session_id}')
def get_session(session_id:str):
    s = _session(session_id)
    return clean_tree({'session_id':s['id'],'messages':s['messages'],'state':s['state'],'version':s['version']})


@app.get('/api/sessions/{session_id}/state')
def get_state(session_id:str,version:int | None=None):
    s = _session(session_id)
    state = s['state'] if version is None else STORE.historical(session_id,version)
    if state is None:
        raise HTTPException(404,'версия не найдена')
    return {'state':clean_tree(state),'version':state['version']}


@app.get('/api/sessions/{session_id}/stream')
async def stream(session_id:str,request:Request,last_event_id:int=Header(0),after:int=0):
    _session(session_id)
    async def events():
        cursor = max(last_event_id,after)
        ticks = 0
        while not await request.is_disconnected():
            if STORE.get_session(session_id) is None:
                return
            rows = STORE.stream_since(session_id,cursor)
            for row in rows:
                cursor = row['id']
                yield 'id: '+str(cursor)+'\nevent: '+row['kind']+'\ndata: '+json.dumps(clean_tree(row['payload']),ensure_ascii=False)+'\n\n'
            if not rows:
                if ticks%40==0:
                    yield ': heartbeat\n\n'
                await asyncio.sleep(.25)
            ticks += 1
    return StreamingResponse(events(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})


@app.post('/api/sessions/{session_id}/messages')
async def post_message(session_id:str,body:UserMessageRequest,idempotency_key:str | None=Header(None)):
    event = {'kind':'message','text':body.text}
    if body.user_name:
        event['user_name'] = body.user_name
    return reply(await run_turn(session_id,event,idempotency_key))


@app.post('/api/sessions/{session_id}/actions')
async def post_action(session_id:str,action:Action,idempotency_key:str | None=Header(None)):
    fields = action.model_dump(exclude_none=True)
    version = fields.pop('version',None)
    event = {'kind':'action','action':fields,'version':version}
    if user_name := fields.pop('user_name',None):
        event['user_name'] = user_name
    return reply(await run_turn(session_id,event,idempotency_key))


@app.get('/api/sessions/{session_id}/cart')
def get_cart(session_id:str):
    s = _session(session_id)
    return clean_tree(s['cart'] or {'session_id':s['id'],'bundle':None,'total_rub':0,'checks':[],'ready':False})


@app.post('/api/sessions/{session_id}/cart')
async def add_to_cart(session_id:str,body:AddToCartRequest,idempotency_key:str | None=Header(None)):
    return reply(await run_turn(session_id,{'kind':'cart',**body.model_dump()},idempotency_key))


@app.post('/api/sessions/{session_id}/checkout')
async def checkout(session_id:str,body:CheckoutRequest,idempotency_key:str | None=Header(None)):
    return reply(await run_turn(session_id,{'kind':'checkout',**body.model_dump()},idempotency_key))


@app.get('/api/orders/{order_id}')
def get_order(order_id:str):
    order = STORE.get_order(order_id)
    if order is None:
        raise HTTPException(404,'заказ не найден')
    _session(order['session_id'])
    return clean_tree(order)


@app.post('/api/orders/{order_id}/requests')
async def create_request(order_id:str,body:PostPurchaseRequestCreate,idempotency_key:str | None=Header(None)):
    order = get_order(order_id)
    return reply(await run_turn(order['session_id'],{'kind':'post_purchase','order_id':order_id,
        'request_kind':body.kind,'comment':body.comment},idempotency_key))


app.mount('/',mcp_app)
