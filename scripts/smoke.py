"""Путь REST и внешнего MCP до корзины в поднятом compose, без ключей LLM."""
import argparse
import asyncio
import uuid
import httpx
from fastmcp import Client

MESSAGE = 'к морю в ноябре из Москвы на неделю вдвоём'


async def scenario(base,*,checkout=False,legacy=False):
    async with httpx.AsyncClient(base_url=base, timeout=25) as http:
        async def post(path, data=None):
            response = await http.post(path, json=data, headers={'Idempotency-Key':uuid.uuid4().hex})
            response.raise_for_status()
            return response.json()
        first = await post('/api/sessions')
        sid = first['session_id']
        first = await post(f'/api/sessions/{sid}/messages', {'text':MESSAGE})
        assert first['state']['stage'] == 'destinations'
        dest = first['state']['destinations'][0]['destination_id']
        second = await post(f'/api/sessions/{sid}/actions', {'type':'select_destination','destination_id':dest})
        bundle = next(b['bundle_id'] for b in second['state']['bundles'] if b['label'] == 'balanced')
        third = await post(f'/api/sessions/{sid}/actions', {'type':'select_bundle','bundle_id':bundle})
        assert third['state']['stage'] == 'cart'
        cart = (await http.get(f'/api/sessions/{sid}/cart')).json()
        assert cart['ready'] and cart['bundle']['bundle_id'] == bundle
        print('REST: до корзины, проверки состыковок пройдены')
        if checkout:
            order=await post(f'/api/sessions/{sid}/checkout',{'contact_name':'Тест запуска','payment_method':'mock_card'})
            restored=(await http.get('/api/orders/'+order['order_id'])).json()
            assert restored['order_id']==order['order_id'] and restored['session_id']==sid
            print('REST: имитация заказа и чтение заказа пройдены')
    if legacy:
        return  # Старый внешний MCP main хранит state у клиента, это другой контракт.
    async with Client(base + '/mcp') as mcp:
        tools = await mcp.list_tools()
        assert all('state' not in tool.input_schema['properties'] for tool in tools)
        first = (await mcp.call_tool('plan_trip', {'idempotency_key':str(uuid.uuid4()),'message':MESSAGE})).data
        sid = first['session_id']
        second = (await mcp.call_tool('select', {'session_id':sid,'idempotency_key':str(uuid.uuid4()),
            'destination_id':first['destinations'][0]['destination_id']})).data
        third = (await mcp.call_tool('select', {'session_id':sid,'idempotency_key':str(uuid.uuid4()),'bundle_id':second['bundles'][1]['bundle_id']})).data
        assert third['stage'] == 'cart'
        print('MCP: handshake, tools/list и путь до корзины через Gateway')


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--url', default='http://localhost:8080')
    args.add_argument('--checkout',action='store_true',help='также проверить имитацию заказа')
    args.add_argument('--legacy',action='store_true',help='REST старого main, без нового MCP-контракта')
    options=args.parse_args()
    asyncio.run(scenario(options.url.rstrip('/'),checkout=options.checkout,legacy=options.legacy))
