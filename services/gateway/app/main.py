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
from app import outbox
from app.mcp_server import mcp
configure()
mcp_app = mcp.http_app(path='/mcp')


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


@app.post('/api/sessions')
async def create_session(idempotency_key: str | None = Header(None)):
    key = idempotency_key or str(uuid.uuid4())
    if not key or len(key)>200:
        raise HTTPException(422,'неверный Idempotency-Key')
    sid = 's_'+uuid.uuid5(uuid.NAMESPACE_URL,'odin-session:'+key).hex
    STORE.new_session(sid)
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
    return clean_tree(order)


@app.post('/api/orders/{order_id}/requests')
async def create_request(order_id:str,body:PostPurchaseRequestCreate,idempotency_key:str | None=Header(None)):
    order = get_order(order_id)
    return reply(await run_turn(order['session_id'],{'kind':'post_purchase','order_id':order_id,
        'request_kind':body.kind,'comment':body.comment},idempotency_key))


app.mount('/',mcp_app)
