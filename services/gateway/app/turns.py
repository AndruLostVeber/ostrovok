"""Единственный оркестратор: проверки → вычисление без БД → CAS и атомарная запись."""
import asyncio
import copy
import hashlib
import hmac
import json
import os
import uuid
from collections import defaultdict
from fastapi import HTTPException
from common.grpc import call_context,timeout
from common.schemas import validate_state,validate_patch
from common.sanitize import clean_tree,display_name,REFUSAL
from app import agent_client,mock_agent,neighbors
from app.store import STORE,Conflict,LeaseLost,now
from app.identity import current_user
from app.trip_summary import trip_summary

_session_locks = defaultdict(asyncio.Lock)
AGENT_MODE = os.getenv('AGENT_MODE','live')
last_llm_mode = {'value':'none'}


def session(sid):
    value = STORE.get_session(sid)
    if value is None or (current_user.get() and value.get('user_id')!=current_user.get()):
        raise HTTPException(404,'сессия не найдена')
    return value


def strings(value):
    if isinstance(value,str):
        yield value
    elif isinstance(value,list):
        for item in value:
            yield from strings(item)
    elif isinstance(value,dict):
        for key,item in value.items():
            yield key
            yield from strings(item)


def request_hash(sid,event):
    payload = json.dumps({'session':sid,'event':event},sort_keys=True,ensure_ascii=False,separators=(',',':'))
    return hmac.new(os.getenv('IDEMPOTENCY_HASH_SECRET','local-development').encode(),payload.encode(),hashlib.sha256).hexdigest()


def conflict(s):
    return HTTPException(409,{'message':'План уже изменился. Обновите карточки.','state':s['state'],'version':s['version']})


def validate_event(s,event):
    action = event.get('action') or {}
    if action.get('type')=='update_brief':
        try:
            validate_patch(action.get('patch'))
        except Exception:
            raise HTTPException(422,'неверный патч брифа')
    if event.get('version') is not None and event['version']!=s['version']:
        raise conflict(s)
    field,items = (None,[])
    if action.get('type')=='select_destination':
        field,items = 'destination_id',s['state']['destinations']
    elif action.get('type')=='select_bundle' or event['kind']=='cart':
        field,items = 'bundle_id',s['state']['bundles']
    if field and not any(item.get(field)==(action.get(field) or event.get(field)) for item in items):
        raise conflict(s)
    if action.get('type') in ('answer_question','skip_question') and action.get('question_id') not in s['state']['pending_questions']:
        raise conflict(s)
    if action.get('type')=='answer_question' and action.get('option_ids'):
        card = next((block for message in reversed(s['messages']) for block in message['blocks']
            if block.get('type')=='question_card' and block.get('question_id')==action.get('question_id')),None)
        allowed = {str(option['id']) for option in card.get('options',[])} if card else set()
        if set(action['option_ids'])-allowed or (card and card.get('mode')=='single' and len(action['option_ids'])!=1):
            raise HTTPException(422,'ответ не входит в варианты карточки')



def facts(state):
    return {'brief':state.get('brief',{}),'summary':state.get('summary',{}),
        'bundles':state.get('bundles',[]),'destinations':state.get('destinations',[])}


async def put_in_cart(s,bundle_id):
    bundle = next(b for b in s['state']['bundles'] if b['bundle_id']==bundle_id)
    result = {'ok':not any(c['status']=='fail' for c in bundle['checks']),'checks':bundle['checks']}
    if AGENT_MODE!='mock':
        result = await agent_client.validate(bundle,s['state']['brief'])
    s['cart'] = {'session_id':s['id'],'bundle':bundle,'total_rub':bundle['total_rub'],'checks':result['checks'],'ready':result['ok']}
    s['state'].update(stage='cart',selected_bundle_id=bundle_id)
    s['state']['summary'] = trip_summary(s['state'])


async def compute(s,event,on_step,user_name=''):
    kind = event['kind']
    if (event.get('action') or {}).get('type')=='select_bundle':
        await put_in_cart(s,event['action']['bundle_id'])
        return {'state':s['state'],'messages':[{'text':'Пакет добавлен в корзину. Проверьте условия перед имитацией оплаты.','blocks':[]}],'trace':[]}
    if kind in ('checkout','post_purchase','cart'):
        order = None
        if kind=='cart':
            await put_in_cart(s,event['bundle_id'])
        elif kind=='checkout':
            cart = s['cart']
            if not cart or not cart['bundle'] or not cart['ready']:
                raise HTTPException(409,'корзина пуста или не готова')
            order = STORE.get_order(s['state']['order_id']) if s['state'].get('order_id') else None
            if order is None:
                order = {'order_id':'o_'+uuid.uuid4().hex,'session_id':s['id'],'status':'paid_mock',
                    'total_rub':cart['total_rub'],'bundle':cart['bundle'],'created_at':now(),'requests':[],
                    'contact_name':event['contact_name']}
            s['state'].update(stage='ordered',order_id=order['order_id'])
        else:
            order = STORE.get_order(event['order_id'])
            if order is None or order['session_id']!=s['id']:
                raise HTTPException(404,'заказ не найден')
            req = {'id':'pr_'+uuid.uuid4().hex,'kind':event['request_kind'],'status':'pending',
                'comment':event.get('comment',''),'agent_note':'Запрос передан (имитация).'}
            order['requests'].append(req)
            if req['kind']=='change_dates':
                order['status'] = 'change_requested'
        return {'state':s['state'],'messages':[],'trace':[],'order':order,
            'extra':s['cart'] if kind=='cart' else req if kind=='post_purchase' else order}
    ctx,degraded = await neighbors.memory_context(s)
    if user_name:
        # Имя из профиля браузера живёт только в контексте хода: в событие, историю и outbox оно не попадает.
        ctx['profile'] = {**ctx.get('profile',{}),'name':user_name}
    request = {'session_id':s['id'],'state':s['state'],'event':event,'user_id':s.get('user_id') or '',**ctx}
    reply = mock_agent.turn(request) if AGENT_MODE=='mock' else await agent_client.turn(request,on_step)
    last_llm_mode['value'] = reply.get('llm_mode','none')
    validate_state(reply['state'])
    reset = (event.get('action') or {}).get('type')=='reset'
    if (not reset and reply['state'].get('order_id')!=s['state'].get('order_id')) or (reply['state']['stage']=='ordered' and s['state']['stage']!='ordered'):
        raise ValueError('агент не владеет заказом')
    if AGENT_MODE!='mock' and reply['state'].get('version',0)!=s['version']:
        raise ValueError('агент изменил версию')
    s['state'] = reply['state']
    if (event.get('action') or {}).get('type')=='select_bundle':
        await put_in_cart(s,event['action']['bundle_id'])
    elif s['state']['stage']=='cart' and (not s['cart'] or s['cart']['bundle']['bundle_id']!=s['state'].get('selected_bundle_id')):
        # Автовыбор моделью — только предложение; корзину создаёт явный клик.
        s['state'].update(stage='options',selected_bundle_id=None)
        reply['messages'] = [{'text':'Выберите пакет кнопкой, чтобы добавить его в корзину.','blocks':
            [{'type':'bundle_comparison','items':s['state']['bundles']}]}]
    if s['state']['stage'] not in ('cart','ordered'):
        s['cart'] = None
    reply.setdefault('trace',[]).append({'node':'memory','summary':'История из Gateway' if degraded else 'Контекст памяти',
        'status':'skipped' if degraded else 'ok','duration_ms':0})
    return reply


_active_turns = set()


def rejection_details(before,after):
    """Передаём новые отказы со страной из карточек; несколько курортов одной страны — один отказ."""
    previous = set(before['brief'].get('excluded_destinations') or [])
    added = sorted(set(after['brief'].get('excluded_destinations') or [])-previous)
    if not added:
        return []
    catalog = {d['destination_id']:d for d in [*before.get('destinations',[]),*after.get('destinations',[])]}
    rejected = [{key:catalog.get(did,{}).get(key) for key in ('city','country')}
        | {'destination_id':did} for did in added]
    countries = sorted({d['country'] for d in rejected if isinstance(d.get('country'),str) and d['country']})
    # Неизвестные стране ID сохраняем для истории, но страну по коду не выдумываем.
    if not countries:
        return [{'rejected_destinations':rejected}]
    return [{'country':country,'rejected_destinations':rejected} for country in countries]


async def run_turn(sid,event,idempotency_key):
    s = session(sid)
    if not idempotency_key or len(idempotency_key)>200:
        raise HTTPException(422,'нужен Idempotency-Key длиной до 200 символов')
    idempotency_key = hashlib.sha256((s['user_id']+':'+idempotency_key).encode()).hexdigest()
    digest = request_hash(sid,event)
    saved = STORE.replay(idempotency_key,sid,digest)
    if saved is not None:
        return saved
    if sid in _active_turns:
        raise HTTPException(429,'В этой поездке уже выполняется ход')
    _active_turns.add(sid)
    try:
        async with STORE.user_lock(s['user_id'],sid=sid):
            s = session(sid)  # За время ожидания блокировки Forget мог уже завершиться.
            if not STORE.admit_turn(s['user_id']):
                raise HTTPException(404,'пользователь не найден')
            return await _run_turn(sid,event,idempotency_key)
    finally:
        _active_turns.discard(sid)


async def _run_turn(sid,event,idempotency_key):
    if not idempotency_key or len(idempotency_key)>200:
        raise HTTPException(422,'нужен Idempotency-Key длиной до 200 символов')
    # На ключе сериализуем быстрый путь, CAS и lease обеспечивают несколько процессов.
    async with _session_locks[sid]:
        duration = float(os.getenv('TURN_DEADLINE_S','25'))
        with call_context(sid,uuid.uuid4().hex,session(sid).get('user_id') or '',remaining=duration):
            owner = uuid.uuid4().hex
            digest = request_hash(sid,event)
            session(sid)
            while True:
                state,saved = STORE.reserve(idempotency_key,sid,digest,owner,duration+5)
                if state=='mismatch':
                    raise HTTPException(422,'ключ уже использован для другого запроса')
                if state=='done':
                    return saved
                if state=='owned':
                    break
                if timeout()<.1:
                    raise HTTPException(409,'запрос с этим ключом ещё выполняется')
                await asyncio.sleep(.05)
            STORE.stream_step(sid,{'node':'gateway','summary':'Проверяю безопасность ввода','turn_id':owner,'version':session(sid)['version']})
            guards = []
            event = copy.deepcopy(event)
            user_name = display_name(event.pop('user_name',None))
            input_text = event.get('text') or (event.get('action') or {}).get('free_text')
            try:
                async with asyncio.timeout(timeout()):
                    # Проверяем каждую пользовательскую строку отдельно: позднее поле
                    # не может спрятаться за лимитом длины первой строки.
                    action = event.get('action') or {}
                    patch = action.get('patch')
                    if action.get('type')=='update_brief':
                        try:
                            validate_patch(patch)
                        except Exception:
                            raise HTTPException(422,'неверный патч брифа')
                    texts = [input_text] if input_text else []
                    texts += list(strings(patch)) if patch else []
                    texts += [event[k] for k in ('contact_name','comment') if event.get(k)]
                    if sum(len(text) for text in texts)>12000:
                        raise HTTPException(422,'слишком большой запрос')
                    for text in texts:
                        verdict = await neighbors.guard(sid,text=text)
                        guards.append(('in',verdict))
                        if verdict['verdict']=='block':
                            return refusal(sid,event,idempotency_key,owner,guards,digest=digest)
                        if text==input_text:
                            if 'text' in event:
                                event['text'] = verdict['sanitized_text']
                            else:
                                event['action']['free_text'] = verdict['sanitized_text']
                    event = clean_tree(event)
                    for attempt in range(2):
                        s = session(sid)
                        validate_event(s,event)
                        async def step(value):
                            # Произвольные summary/metadata не покидают Gateway до выходного контура.
                            labels = {'apply_event':'Разбираю запрос','destinations':'Выбираю направление',
                                'options':'Собираю варианты','picked':'Проверяю пакет','clarify':'Уточняю условия'}
                            STORE.stream_step(sid,{'node':'agent','summary':labels.get(value.node,'Планирую поездку'),
                                'attempt':attempt+1,'turn_id':owner,'version':s['version']})
                        before_state = copy.deepcopy(s['state'])
                        reply = await compute(s,event,step,user_name)
                        s['state'] = clean_tree(reply['state'])
                        s['cart'] = clean_tree(s['cart'])
                        s['state']['version'] = s['version']+1
                        validate_state(s['state'])
                        output = await neighbors.guard(sid,messages=reply['messages'],facts=facts(s['state']))
                        if output['verdict']=='block':
                            return refusal(sid,event,idempotency_key,owner,guards+[('out',output)],digest=digest,user_text=event.get('text'),
                                text='Не удалось безопасно подготовить ответ. Попробуйте уточнить поездку.')
                        trace = clean_tree(reply.get('trace',[]))
                        for direction,v in guards+[('out',output)]:
                            trace.append({'node':'guards','summary':direction+': '+v['verdict']+(' · guards=degraded' if v['degraded'] else ''),
                                'status':'skipped' if v['degraded'] else 'ok','duration_ms':v['latency_ms']})
                        messages = []
                        if input_text:
                            messages.append(STORE.message('user',event.get('text') or event['action']['free_text']))
                        for item in clean_tree(output['messages']):
                            messages.append(STORE.message('agent',item['text'],item.get('blocks',[]),trace))
                        body = {'session_id':sid,'messages':messages,'state':s['state'],'version':s['version']+1,'trace':trace,**reply.get('extra',{})}
                        response = {'status':201 if event['kind'] in ('checkout','post_purchase') else 200,'body':clean_tree(body)}
                        action = (event.get('action') or {}).get('type')
                        preference = 'chose' if action=='select_bundle' or event['kind'] in ('checkout','closed','cart') else 'rejected' if action=='reject_destination' else 'edited' if action=='update_brief' else None
                        details = clean_tree(rejection_details(before_state,s['state']))
                        if details:
                            preference = 'rejected'
                        preference_event = event if preference!='rejected' else {**event,'action':{'type':'reject_destination'}}
                        try:
                            return STORE.commit_turn(s,preference_event,idempotency_key,owner,response,messages,guards+[('out',output)],
                                order=clean_tree(reply.get('order')),preference=preference,preference_details=details)
                        except Conflict:
                            if attempt:
                                raise conflict(session(sid))
                            # Старое ожидаемое v не мешает переиграть обычное сообщение на новом состоянии.
            except LeaseLost:
                return lease_response(sid,idempotency_key,digest)
            except HTTPException as exc:
                return error(sid,event,idempotency_key,owner,guards,exc.status_code,exc.detail,digest)
            except Exception:
                return error(sid,event,idempotency_key,owner,guards,502,'Не удалось выполнить ход. Попробуйте ещё раз.',digest)


def refusal(sid,event,key,owner,guards,*,digest,user_text=None,text=REFUSAL):
    s = session(sid)
    labels = {label for _,v in guards for label in v.get('labels',[])}
    if labels & {'телефон','паспорт','карта','email','pii'} or any('pii' in label for label in labels):
        text = 'Не пишите паспорт и карту в чат — их спросим при оформлении. '+text
    messages = [STORE.message('user',user_text or '[запрос отклонён]'),STORE.message('agent',text,
        blocks=[{'type':'notice','level':'warn','text':'Ответ проверки безопасности'}],trace=[
        {'node':'guards','summary':'Запрос отклонён'+(' · guards=degraded' if any(v['degraded'] for _,v in guards) else ''),
         'status':'skipped','duration_ms':0}])]
    body = {'session_id':sid,'messages':messages,'state':s['state'],'version':s['version'],'trace':messages[-1]['trace'],'refused':True}
    try:
        return STORE.commit_turn(s,{'kind':'refusal'},key,owner,{'status':200,'body':body},messages,guards,change=False)
    except LeaseLost:
        return lease_response(sid,key,digest)


def error(sid,event,key,owner,guards,status,detail,digest):
    s = session(sid)
    body = {'detail':clean_tree(detail),'session_id':sid,'messages':[],'state':s['state'],'version':s['version'],'trace':[]}
    try:
        return STORE.commit_turn(s,{'kind':'error'},key,owner,{'status':status,'body':body},[],guards,change=False)
    except LeaseLost:
        return lease_response(sid,key,digest)


def lease_response(sid,key,digest):
    saved = STORE.replay(key,sid,digest)
    if saved is not None:
        return saved
    s = session(sid)
    return {'status':409,'body':{'detail':'Запрос с этим ключом выполняется другим процессом.',
        'session_id':sid,'messages':[],'state':s['state'],'version':s['version'],'trace':[]}}
