"""Публичный MCP исходной версии; state хранит клиент, оплаты в этом контракте нет."""
import asyncio
from fastmcp import Client

async def main():
    async with Client('http://web:8080/mcp') as mcp:
        tools=await mcp.list_tools()
        assert {tool.name for tool in tools}>={'plan_trip','select'}
        first=(await mcp.call_tool('plan_trip',{'message':'к морю в ноябре из Москвы на неделю вдвоём'})).data
        assert first['stage']=='destinations'
        second=(await mcp.call_tool('select',{'state':first['state'],
            'destination_id':first['destinations'][0]['destination_id']})).data
        bundle=next(b for b in second['bundles'] if b['label']=='balanced')
        third=(await mcp.call_tool('select',{'state':second['state'],'bundle_id':bundle['bundle_id']})).data
        assert third['stage']=='cart' and third['state']['selected_bundle_id']==bundle['bundle_id']
        print('Legacy MCP: handshake, tools/list, plan_trip/select до выбранного пакета — OK')

asyncio.run(main())
