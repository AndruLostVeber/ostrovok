"""Клиенты необязательных соседей с ограниченным временем ожидания."""
import asyncio
import json
import os
from common.grpc import SCHEMA_VERSION,channel,timeout,metadata
from common.generated import guards_pb2 as gp, guards_pb2_grpc as gr, memory_pb2 as mp, memory_pb2_grpc as mr
from common.sanitize import input_verdict,output_verdict,clean_tree


async def guard(sid,*,text=None,messages=None,facts=None):
    try:
        async with channel(os.getenv('GUARDS_ADDR','guards:50055'),retries=False) as c:
            stub = gr.GuardsStub(c)
            if text is not None:
                value = await stub.CheckInput(gp.InputRequest(session_id=sid,channel='gateway',text=text,locale='ru'),
                    timeout=timeout(float(os.getenv("GUARDS_RPC_TIMEOUT_S","1"))),metadata=metadata())
                extra = {'sanitized_text':value.sanitized_text,'refusal_text':value.refusal_text}
            else:
                value = await stub.CheckOutput(gp.OutputRequest(session_id=sid,messages_json=json.dumps(messages,ensure_ascii=False),
                    facts_json=json.dumps(facts,ensure_ascii=False),schema_version=SCHEMA_VERSION),timeout=timeout(float(os.getenv("GUARDS_RPC_TIMEOUT_S","1"))),metadata=metadata())
                extra = {'messages':json.loads(value.messages_json)}
                if not isinstance(extra['messages'],list):
                    raise ValueError('неверный формат сообщений')
            if not value.policy_version:
                raise ValueError('нет версии политики')
            return clean_tree({'policy_version':value.policy_version,'verdict':gp.Verdict.Name(value.verdict).lower(),'labels':list(value.labels),'rules':list(value.rules),
                'score':value.score,'degraded':value.degraded,'latency_ms':value.latency_ms,**extra})
    except Exception:
        result = input_verdict(text) if text is not None else output_verdict(messages,facts)
        result['degraded'] = True
        if os.getenv('GUARDS_FAIL_MODE','open')=='closed':
            result['verdict'] = 'block'
        return result


async def memory_context(session):
    fallback = clean_tree({'history':[{'role':m['role'],'text':m['text']} for m in session['messages'][-10:]],'profile':{}})
    profile = {}
    try:
        async with asyncio.timeout(min(.3,timeout())):
            async with channel(os.getenv('MEMORY_ADDR','memory:50054'),retries=False) as c:
                stub = mr.MemoryStub(c)
                profile = {}
                if not session['messages'] and session.get('user_id'):
                    response = await stub.Profile(mp.UserRequest(user_id=session['user_id']),timeout=timeout(.3),metadata=metadata())
                    profile = json.loads(response.profile_json or '{}')
                value = await stub.Context(mp.ContextRequest(session_id=session['id']),timeout=timeout(.3),metadata=metadata())
                if value.stale or (not value.summary and not value.story):
                    return clean_tree({**fallback,'profile':profile}),True
                return clean_tree({'history':[{'role':m.role,'text':m.text} for m in value.story],
                    'summary':value.summary,'profile':profile}),False
    except Exception:
        return {**fallback,'profile':clean_tree(profile)},True


async def forget(uid):
    async with channel(os.getenv('MEMORY_ADDR','memory:50054'),retries=False) as c:
        reply = await mr.MemoryStub(c).Forget(mp.UserRequest(user_id=uid),timeout=timeout(3),metadata=metadata())
        if not reply.ok:
            raise RuntimeError('память не подтвердила удаление')


async def merge(src,dst):
    async with channel(os.getenv('MEMORY_ADDR','memory:50054'),retries=False) as c:
        reply = await mr.MemoryStub(c).Merge(mp.MergeRequest(from_user_id=src,to_user_id=dst),timeout=timeout(3),metadata=metadata())
        if not reply.ok:
            raise RuntimeError('память не подтвердила перенос')


async def profile(uid):
    async with asyncio.timeout(min(.5,timeout())):
        async with channel(os.getenv('MEMORY_ADDR','memory:50054'),retries=False) as c:
            reply = await mr.MemoryStub(c).Profile(mp.UserRequest(user_id=uid),timeout=timeout(.5),metadata=metadata())
            return clean_tree(json.loads(reply.profile_json or '{}'))


async def deliver(row):
    async with channel(os.getenv('MEMORY_ADDR','memory:50054'),retries=False) as c:
        stub = mr.MemoryStub(c)
        if row['topic']=='memory.Append':
            reply = await stub.Append(mp.AppendRequest(**row['payload']),timeout=timeout(1),metadata=metadata())
        else:
            reply = await stub.Remember(mp.RememberRequest(**row['payload']),timeout=timeout(1),metadata=metadata())
        if not reply.ok:
            raise RuntimeError('память не подтвердила событие')
