"""Проверка настоящей сети запущенного Compose, без секретов в выводе."""
import argparse
import json
import os
import subprocess
import time
import uuid


def docker(*args,check=True):
    return subprocess.run(['docker',*args],text=True,capture_output=True,check=check)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--project',default=os.getenv('COMPOSE_PROJECT_NAME','odin-zapros'))
    args=parser.parse_args()
    services=['agent','gateway','parsing','llm','postgres','redis','web']
    containers={}
    for service in services:
        ids=docker('compose','-p',args.project,'ps','-q',service).stdout.split()
        assert len(ids)==1, f'нужен один запущенный {service}'
        containers[service]=json.loads(docker('inspect',ids[0]).stdout)[0]
    agent=containers['agent']
    networks=agent['NetworkSettings']['Networks']
    assert len(networks)==1, 'агент подключён к лишним сетям'
    rpc_network=next(iter(networks))
    assert json.loads(docker('network','inspect',rpc_network).stdout)[0]['Internal'], 'сеть агента имеет внешний маршрут'
    env=dict(item.split('=',1) for item in agent['Config']['Env'])
    assert not any('DATABASE_URL' in key or key.endswith(('_API_KEY','_CREDENTIALS','_DB_PASSWORD')) for key in env)
    assert not agent['Mounts'], 'у агента не должно быть persistent mounts'
    allowed=[(service,port) for service,port in [('parsing',50052),('llm',50053)]]
    denied=[]
    for service,port in [('gateway',8000),('postgres',5432),('redis',6379),('web',8080)]:
        denied.extend((net['IPAddress'],port) for net in containers[service]['NetworkSettings']['Networks'].values())
    default=next(net for net in containers['gateway']['NetworkSettings']['Networks'] if net!=rpc_network)
    sink=None
    try:
        # Контролируемый адрес в default-сети: Gateway его видит, агент — нет.
        name='odin-isolation-'+uuid.uuid4().hex[:12]
        server='import socket;s=socket.socket();s.bind(("0.0.0.0",8099));s.listen();\nwhile True:\n c,_=s.accept();c.close()'
        sink=docker('run','-d','--rm','--name',name,'--network',default,
            'odin-zapros-tests:core','python','-u','-c',server).stdout.strip()
        address=json.loads(docker('inspect',sink).stdout)[0]['NetworkSettings']['Networks'][default]['IPAddress']
        probe='import socket;s=socket.create_connection(("127.0.0.1",8099),.5);s.close()'
        for _ in range(30):
            if docker('exec',sink,'python','-c',probe,check=False).returncode==0:
                break
            time.sleep(.1)
        else:
            raise AssertionError('контрольный listener не запустился')
        positive=f'import socket;s=socket.create_connection(({address!r},8099),1);s.close()'
        docker('exec',containers['gateway']['Id'],'python','-c',positive)
        denied.append((address,8099))
        code='''import json,socket,sys
allowed,denied=json.loads(sys.argv[1])
for host,port in allowed:
    with socket.create_connection((host,port),1): pass
for host,port in denied:
    try:
        connection=socket.create_connection((host,port),.3)
    except OSError: continue
    connection.close()
    raise AssertionError("агент видит запрещённый endpoint: "+host+":"+str(port))
with open('/proc/net/route') as routes:
    assert not any(line.split()[1]=='00000000' for line in list(routes)[1:]), 'у агента есть default route'
print('agent: parsing/llm доступны; БД, Redis, Gateway, web и внешняя сеть недоступны')
'''
        result=docker('exec',agent['Id'],'python','-c',code,json.dumps([allowed,denied]))
        print(result.stdout.strip())
    finally:
        if sink:
            docker('rm','-f',sink,check=False)


if __name__=='__main__':
    main()
