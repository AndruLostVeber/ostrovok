"""REST-проверка запуска до имитации заказа; работает со старым main и новым Gateway."""
import argparse
import json
import time
import uuid
from pathlib import Path
from http.cookiejar import CookieJar
from urllib.request import Request,build_opener,HTTPCookieProcessor


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--url',default='http://localhost:8080')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    started=time.perf_counter()
    browser=build_opener(HTTPCookieProcessor(CookieJar()))
    def request(path,data=None):
        headers={'Content-Type':'application/json','Idempotency-Key':uuid.uuid4().hex}
        payload=json.dumps(data,ensure_ascii=False).encode() if data is not None else None
        with browser.open(Request(args.url.rstrip('/')+path,data=payload,headers=headers),timeout=30) as response:
            result=json.load(response)
        assert not any(block.get('type')=='notice' and block.get('level')=='warn'
            for message in result.get('messages',[]) for block in message.get('blocks',[])), 'сценарий содержит предупреждение; проверьте fallback'
        return result
    assert request('/health')=={'status':'ok'}
    first=request('/api/sessions',{})
    sid=first['session_id']
    reply=request(f'/api/sessions/{sid}/messages',{'text':'к морю в ноябре из Москвы на неделю вдвоём'})
    assert reply['state']['stage']=='destinations'
    selected=request(f'/api/sessions/{sid}/actions',{'type':'select_destination',
        'destination_id':reply['state']['destinations'][0]['destination_id']})
    bundle=next(b for b in selected['state']['bundles'] if b['label']=='balanced')
    request(f'/api/sessions/{sid}/actions',{'type':'select_bundle','bundle_id':bundle['bundle_id']})
    assert request(f'/api/sessions/{sid}/cart')['ready']
    order=request(f'/api/sessions/{sid}/checkout',{'contact_name':'Тест запуска','payment_method':'mock_card'})
    assert order['status']=='paid_mock'
    assert request('/api/orders/'+order['order_id'])['order_id']==order['order_id']
    meta=request('/api/meta')
    assert meta['agent_mode']=='live' and meta['llm_mode']=='none', 'нужен реальный агент без LLM-ключей'
    result={'health':'ok','cart':'ok','mock_order':'ok','agent_mode':'live','llm_mode':'none',
        'scenario_seconds':round(time.perf_counter()-started,2)}
    if args.output:
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    main()
