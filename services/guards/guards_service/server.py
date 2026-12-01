"""Сервис L1. Одинаковые правила используются в Gateway при деградации."""
import asyncio
import json
from common.grpc import serve
from common.generated import guards_pb2 as pb, guards_pb2_grpc as rpc
from common.sanitize import input_verdict, output_verdict, policy

VERDICTS = {'allow':pb.ALLOW,'sanitize':pb.SANITIZE,'block':pb.BLOCK}


class Service(rpc.GuardsServicer):
    async def CheckInput(self,request,context):
        result = input_verdict(request.text)
        result['verdict'] = VERDICTS[result['verdict']]
        return pb.InputVerdict(**result)

    async def CheckOutput(self,request,context):
        result = output_verdict(json.loads(request.messages_json),json.loads(request.facts_json or '{}'))
        result['messages_json'] = json.dumps(result.pop('messages'),ensure_ascii=False)
        result['verdict'] = VERDICTS[result['verdict']]
        return pb.OutputVerdict(**result)

    async def Status(self,request,context):
        return pb.StatusResponse(ok=True,policy_version=policy()['version'],classifier='off',llm=False)


if __name__=='__main__':
    asyncio.run(serve(rpc.add_GuardsServicer_to_server,Service(),50055))
