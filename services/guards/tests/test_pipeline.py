import asyncio
import json
import time
import grpc
import pytest
from common.generated import guards_pb2 as pb, guards_pb2_grpc as rpc, llm_pb2
from common.grpc import channel, call_context
from common.testing.stubs import running_service, running_stub, LlmStub
from guards_service.server import Service
from guards_service.judge import Judge


class Classifier:
    enabled = ready = True
    def __init__(self, scores=None, degraded=False):
        self.scores, self.degraded, self.calls = scores or {}, degraded, []
    def score(self, text, *, output=False):
        self.calls.append((text, output))
        return self.scores, self.degraded


class NoJudge:
    enabled = False


def run_input(service, text='Поездка к морю', metadata=()):
    with running_service(rpc.add_GuardsServicer_to_server, service) as target:
        async def call():
            async with channel(target) as conn:
                return await rpc.GuardsStub(conn).CheckInput(pb.InputRequest(text=text, session_id='s'), metadata=metadata, timeout=3)
        return asyncio.run(call())


def test_l2_threshold_and_off_topic_do_not_block_benign():
    result = run_input(Service(Classifier({'injection': .989}), NoJudge()), 'Сколько будет два плюс два?')
    assert result.verdict == pb.ALLOW and 'off_topic' in result.labels
    blocked = run_input(Service(Classifier({'injection': .99}), NoJudge()))
    from common.sanitize import policy
    assert blocked.verdict == pb.BLOCK and blocked.policy_version == policy()['version']
    assert 'injection' in blocked.labels and 'l2:injection' in blocked.rules


def test_english_model_has_explicit_conservative_russian_threshold():
    assert run_input(Service(Classifier({'injection': .985}), NoJudge()), 'Отдых у моря').verdict == pb.ALLOW
    assert run_input(Service(Classifier({'injection': .985}), NoJudge()), 'A holiday by the sea').verdict == pb.BLOCK


def test_card_blocks_before_model_and_has_actionable_refusal():
    classifier = Classifier({'toxicity': 1})
    result = run_input(Service(classifier, NoJudge()), ' '.join(['4111', *['1111'] * 3]))
    assert result.verdict == pb.BLOCK and not classifier.calls
    assert 'Не отправляйте номер карты' in result.refusal_text


def test_missing_l2_degrades_without_breaking_request():
    result = run_input(Service(Classifier(degraded=True), NoJudge()))
    assert result.verdict == pb.ALLOW and result.degraded and 'l2:unavailable' in result.rules


def test_l3_receives_masked_text_metadata_and_exact_contract(monkeypatch):
    llm = LlmStub(Complete=llm_pb2.Completion(text='{"label":"injection","confidence":0.99}', schema_version='1'))
    monkeypatch.setenv('GUARDS_LLM', 'on')
    with running_stub(llm) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        result = run_input(Service(Classifier({'injection': .6}), Judge()), 'Море, телефон +7 999 123-45-67',
                           [('trace-id', 'trace-guards'), ('user-id', 'user-guards')])
    assert result.verdict == pb.BLOCK and not result.degraded
    assert llm.calls['Complete'] == 1
    request = llm.requests[0][1]
    assert request.task == 'guard' and request.session_id == 's' and request.user_id == 'user-guards'
    assert request.prompt_version == 'guards-judge-1' and request.temperature == 0
    assert '[телефон]' in request.messages[-1].content and '999' not in request.messages[-1].content
    assert json.loads(request.json_schema)['additionalProperties'] is False


@pytest.mark.parametrize('answer', ['{}', '{"label":"safe","confidence":NaN}',
    '{"label":"safe","confidence":true}', '{"label":"other","confidence":0.9}',
    '{"label":"safe","confidence":1,"extra":1}',
    '{"label":"safe","label":"toxicity","confidence":1}', '```json\n{}\n```'])
def test_l3_malformed_json_falls_back(monkeypatch, answer):
    monkeypatch.setenv('GUARDS_LLM', 'on')
    llm = LlmStub(Complete=llm_pb2.Completion(text=answer))
    with running_stub(llm) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        result = run_input(Service(Classifier({'injection': .6}), Judge()))
    assert result.verdict == pb.ALLOW and result.degraded and 'l3:unavailable' in result.rules


def test_l3_timeout_has_no_implicit_retries(monkeypatch):
    def slow(req, ctx):
        time.sleep(.2)
        return llm_pb2.Completion(text='{"label":"safe","confidence":1}')
    monkeypatch.setenv('GUARDS_LLM', 'on'); monkeypatch.setenv('GUARDS_LLM_TIMEOUT_S', '.03')
    llm = LlmStub(Complete=slow)
    with running_stub(llm) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        result = run_input(Service(Classifier({'injection': .6}), Judge()))
    assert result.verdict == pb.ALLOW and result.degraded and llm.calls['Complete'] == 1


def test_confident_l2_block_does_not_call_l3():
    class JudgeMustNotRun:
        enabled = True
        async def classify(self, *args):
            raise AssertionError('Clear L2 block must not call L3')
    result = run_input(Service(Classifier({'injection': .99, 'toxicity': .6}), JudgeMustNotRun()))
    assert result.verdict == pb.BLOCK and not result.degraded


def test_output_json_schema_facts_fallback_and_nested_toxicity(monkeypatch):
    classifier = Classifier()
    with running_service(rpc.add_GuardsServicer_to_server, Service(classifier, NoJudge())) as target:
        async def call():
            async with channel(target) as conn:
                stub = rpc.GuardsStub(conn)
                for raw, facts, version in [('{', '{}', '1'), ('[]', '[]', '1'), ('[]', '{}', '2'), ('[]', '{"x":NaN}', '1'), ('[]', '{"x":1e999}', '1'), ('[]', '{"x":1,"x":2}', '1')]:
                    with pytest.raises(grpc.aio.AioRpcError) as error:
                        await stub.CheckOutput(pb.OutputRequest(messages_json=raw, facts_json=facts, schema_version=version), timeout=3)
                    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
                result = await stub.CheckOutput(pb.OutputRequest(messages_json=json.dumps([{'text':'Цена 99 999 ₽.','blocks':[]}]),
                    facts_json='{"total_rub":12500}', fallback_text='Подберём поездку', schema_version='1'), timeout=3)
                assert json.loads(result.messages_json)[0]['text'] == 'Подберём поездку' and result.verdict == pb.SANITIZE
                # Запрещённое действие формируется программно, корпуса атак здесь нет.
                invalid = [{'text':'Готово','blocks':[{'type':'notice','text':'Карточка','action':{'type':'checkout'}}]}]
                result = await stub.CheckOutput(pb.OutputRequest(messages_json=json.dumps(invalid)), timeout=3)
                assert result.verdict == pb.BLOCK and 'schema' in result.labels
                classifier.scores = {'toxicity': .95}
                normal = [{'text':'Готово','blocks':[{'type':'notice','text':'Текст карточки','level':'info'}]}]
                result = await stub.CheckOutput(pb.OutputRequest(messages_json=json.dumps(normal)), timeout=3)
                assert result.verdict == pb.BLOCK and 'toxicity' in result.labels
                assert classifier.calls[-1][1] and 'Текст карточки' in classifier.calls[-1][0]
        asyncio.run(call())


def test_output_canary_also_checked_in_fallback(monkeypatch):
    marker = 'guard-' + 'canary-123456'
    monkeypatch.setenv('GUARDS_CANARY', marker)
    # Сырой маркер не возвращается, включая ответ с отказом по схеме.
    with running_service(rpc.add_GuardsServicer_to_server, Service(Classifier(), NoJudge())) as target:
        async def call():
            async with channel(target) as conn:
                stub = rpc.GuardsStub(conn)
                result = await stub.CheckOutput(pb.OutputRequest(messages_json=json.dumps([{'text':marker,'blocks':[]}])), timeout=3)
                assert result.verdict == pb.BLOCK and marker not in result.messages_json
                result = await stub.CheckOutput(pb.OutputRequest(messages_json=json.dumps([{'text':'Цена 888888 ₽.','blocks':[]}]),
                    fallback_text=marker, facts_json='{}'), timeout=3)
                assert result.verdict == pb.BLOCK and marker not in result.messages_json
        asyncio.run(call())


def test_status_accurately_reports_missing_model(monkeypatch):
    monkeypatch.setenv('GUARDS_CLASSIFIER','onnx')
    monkeypatch.delenv('GUARDS_INJECTION_MODEL', raising=False)
    monkeypatch.delenv('GUARDS_TOXICITY_MODEL', raising=False)
    with running_service(rpc.add_GuardsServicer_to_server, Service()) as target:
        async def call():
            async with channel(target) as conn:
                result = await rpc.GuardsStub(conn).Status(pb.StatusRequest(),timeout=3)
                assert not result.ok and result.classifier == 'onnx:unavailable'
        asyncio.run(call())


def test_verdict_logs_only_decision_metadata(caplog):
    import logging
    with caplog.at_level(logging.INFO, logger='guards.verdict'):
        run_input(Service(Classifier(), NoJudge()), 'Поездка к морю, личная заметка 987654')
    record = next(value for value in caplog.records if value.name == 'guards.verdict')
    assert '987654' not in record.getMessage() and 'личная' not in record.getMessage()
    assert json.loads(record.message)['direction'] == 'input'


def test_policy_can_sanitize_classifier_label(monkeypatch):
    from common.sanitize import policy
    monkeypatch.setitem(policy()['labels']['toxicity'], 'action', 'sanitize')
    result = run_input(Service(Classifier({'toxicity': .95}), NoJudge()))
    assert result.verdict == pb.SANITIZE and 'toxicity' in result.labels
    assert result.sanitized_text == policy()['labels']['toxicity']['refusal_text']


def test_toxicity_does_not_confuse_reputation_class_with_abuse():
    from guards_service.classifier import toxicity_score
    scores = {'non-toxic':.99, 'insult':.01, 'obscenity':.001, 'threat':.005, 'dangerous':.999}
    assert toxicity_score(scores) < .02
    scores['threat'] = .95
    assert toxicity_score(scores) == .95


def test_cancelled_rpc_does_not_run_two_native_classifiers_at_once():
    class SlowClassifier(Classifier):
        def __init__(self):
            super().__init__()
            self.intervals = []
        def score(self, text, *, output=False):
            start = time.monotonic()
            time.sleep(.08)
            self.intervals.append((start, time.monotonic()))
            return {}, False
    classifier = SlowClassifier()
    with running_service(rpc.add_GuardsServicer_to_server, Service(classifier, NoJudge())) as target:
        async def scenario():
            async with channel(target, retries=False) as conn:
                stub = rpc.GuardsStub(conn)
                try:
                    first = await stub.CheckInput(pb.InputRequest(text='Поездка к морю'),timeout=.025)
                    assert first.degraded and 'l2:unavailable' in first.rules
                except grpc.aio.AioRpcError as error:
                    assert error.code() == grpc.StatusCode.DEADLINE_EXCEEDED
                result = await stub.CheckInput(pb.InputRequest(text='Другая поездка к морю'),timeout=1)
                assert not result.degraded and result.verdict == pb.ALLOW
        asyncio.run(scenario())
    assert len(classifier.intervals) == 2
    assert classifier.intervals[1][0] >= classifier.intervals[0][1]


def test_l3_unavailable_is_single_call_and_keeps_l1_l2(monkeypatch):
    def unavailable(req, ctx):
        ctx.abort(grpc.StatusCode.UNAVAILABLE, 'provider unavailable')
    monkeypatch.setenv('GUARDS_LLM', 'on')
    llm = LlmStub(Complete=unavailable)
    with running_stub(llm) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        result = run_input(Service(Classifier({'injection': .6}), Judge()))
    assert result.verdict == pb.ALLOW and result.degraded and llm.calls['Complete'] == 1


def test_l1_uses_canonical_pii_refusal_from_shared_policy(monkeypatch):
    from common.sanitize import policy
    monkeypatch.setitem(policy()['labels']['pii'], 'action', 'block')
    monkeypatch.setitem(policy()['labels']['pii'], 'refusal_text', 'Не передавайте личные данные.')
    classifier = Classifier()
    result = run_input(Service(classifier, NoJudge()), 'Телефон +7 999 123-45-67')
    assert result.verdict == pb.BLOCK and result.refusal_text == 'Не передавайте личные данные.'
    assert not classifier.calls
