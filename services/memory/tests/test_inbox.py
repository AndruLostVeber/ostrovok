import asyncio
from sqlalchemy import text
from common.generated import memory_pb2 as pb
from memory_service.server import Service


def test_append_and_remember_ack_only_after_durable_deduplicated_write(database_connections):
    async def scenario():
        service = Service()
        message = pb.AppendRequest(session_id='s_test',message_id='m_test',text='В Сочи',role='user')
        assert (await service.Append(message,None)).ok
        assert (await service.Append(message,None)).ok
        assert (await service.Remember(pb.RememberRequest(event_id='ev_test',kind='select_destination',session_id='s_test'),None)).ok
    asyncio.run(scenario())
    c = database_connections['memory']
    assert c.execute(text('select count(*) from memory.inbox')).scalar_one()==2
