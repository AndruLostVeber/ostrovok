"""Гварды L1/L2/L3 без состояния; RPC-журнал содержит решения без текста пользователя."""
import asyncio
import json
import logging
import math
import re
import time
import grpc
from common.grpc import serve, timeout
from common.generated import guards_pb2 as pb, guards_pb2_grpc as rpc
from common.sanitize import input_verdict, output_verdict, policy, REFUSAL
from guards_service.classifier import Classifier
from guards_service.judge import Judge, unique_object

VERDICTS = {'allow': pb.ALLOW, 'sanitize': pb.SANITIZE, 'block': pb.BLOCK}
LOG = logging.getLogger('guards.verdict')


class Service(rpc.GuardsServicer):
    def __init__(self, classifier=None, judge=None):
        self.classifier = classifier if classifier is not None else Classifier()
        self.judge = judge if judge is not None else Judge()
        self.capacity = None
        self._validate_policy()

    @staticmethod
    def _validate_policy():
        cfg = policy()
        for label, rule in cfg['labels'].items():
            if rule['action'] not in VERDICTS or not 0 <= rule['threshold'] <= 1:
                raise ValueError('Invalid guard policy')
        low, high = cfg['judge']['borderline']
        if not 0 <= low < high <= 1:
            raise ValueError('Invalid borderline interval')

    @staticmethod
    def _threshold(label, text):
        rule = policy()['labels'][label]
        cyrillic = len(re.findall(r'[а-яё]', text, re.I))
        latin = len(re.findall(r'[a-z]', text, re.I))
        return rule.get('language_thresholds', {}).get('ru', rule['threshold']) if cyrillic > latin else rule['threshold']

    async def _classify(self, result, text, session_id, *, output=False):
        if result['verdict'] == 'block':
            return result
        cfg = policy()
        thresholds = {label: self._threshold(label, text) for label in cfg['labels']}
        # Один CPU-запрос одновременно; ожидание очереди ограничено дедлайном RPC.
        if self.capacity is None:
            self.capacity = asyncio.Semaphore(1)
        try:
            await asyncio.wait_for(self.capacity.acquire(), timeout=timeout(2))
        except TimeoutError:
            scores, degraded = {}, True
        else:
            worker = asyncio.create_task(asyncio.to_thread(self.classifier.score, text, output=output))
            # Отмена RPC не освобождает слот, пока его native-вычисление не завершено.
            worker.add_done_callback(lambda _: self.capacity.release())
            try:
                scores, degraded = await asyncio.wait_for(asyncio.shield(worker), timeout=timeout(2))
            except TimeoutError:
                scores, degraded = {}, True
        result['degraded'] |= degraded
        if degraded:
            result['rules'].append('l2:unavailable')
        low, high = cfg['judge']['borderline']
        borderline = any(low <= score < high for score in scores.values())
        confident_block = any(score >= thresholds[label] and
                              cfg['labels'][label]['action'] == 'block' for label, score in scores.items())
        if self.judge.enabled and borderline and not confident_block:
            try:
                answer = await self.judge.classify(text, session_id)
                label = answer['label']
                result['rules'].append('l3:classified')
                if label in ('injection', 'toxicity'):
                    scores[label] = max(scores.get(label, 0), answer['confidence'])
                elif label == 'off_topic':
                    result['labels'].append('off_topic')
            except Exception:
                result['degraded'] = True
                result['rules'].append('l3:unavailable')
        for label, score in scores.items():
            rule = cfg['labels'][label]
            result['score'] = max(result['score'], score)
            if score >= thresholds[label]:
                result['labels'].append(label)
                result['rules'].append('l2:' + label if 'l3:classified' not in result['rules'] else 'classifier:' + label)
                action = rule['action']
                if action == 'block':
                    result['verdict'] = 'block'
                    if output:
                        result['messages'] = [{'text': rule['refusal_text'], 'blocks': []}]
                    else:
                        result['refusal_text'] = rule['refusal_text']
                elif action == 'sanitize' and result['verdict'] != 'block':
                    result['verdict'] = 'sanitize'
                    if output:
                        result['messages'] = [{'text': rule['refusal_text'], 'blocks': []}]
                    else:
                        result['sanitized_text'] = rule['refusal_text']
        return result

    @staticmethod
    def _finish(result, started, direction):
        result['labels'] = sorted(set(result['labels']))
        result['rules'] = sorted(set(result['rules']))
        result['latency_ms'] = round((time.perf_counter() - started) * 1000)
        result['policy_version'] = policy()['version']
        LOG.info(json.dumps({key: result[key] for key in ('verdict', 'labels', 'rules', 'score', 'degraded',
                                                          'latency_ms', 'policy_version')} | {'direction': direction}))
        result['verdict'] = VERDICTS[result['verdict']]
        return result

    async def CheckInput(self, request, context):
        started = time.perf_counter()
        result = input_verdict(request.text)
        if result['verdict'] == 'block':
            label = 'card' if 'карта' in result['labels'] else 'injection'
            result['refusal_text'] = policy()['labels'][label]['refusal_text']
        if not result['labels'] and not re.search(policy()['travel_pattern'], result['sanitized_text'], re.I):
            result['labels'].append('off_topic')
            result['rules'].append('topic:informational_only')
        result = await self._classify(result, result['sanitized_text'], request.session_id)
        return pb.InputVerdict(**self._finish(result, started, 'input'))

    async def CheckOutput(self, request, context):
        started = time.perf_counter()
        try:
            def finite_float(value):
                number = float(value)
                if not math.isfinite(number):
                    raise ValueError('Nonfinite JSON')
                return number
            def load(value):
                return json.loads(value, object_pairs_hook=unique_object, parse_float=finite_float,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))
            messages = load(request.messages_json)
            facts = load(request.facts_json or '{}')
            if not isinstance(facts, dict) or request.schema_version not in ('', '1'):
                raise ValueError('Invalid facts or schema version')
        except (ValueError, TypeError, RecursionError):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'Invalid JSON or schema_version')
        result = output_verdict(messages, facts, request.fallback_text)
        if result['verdict'] == 'block':
            label = result['labels'][0]
            result['messages'] = [{'text': policy()['labels'].get(label, {}).get('refusal_text') or REFUSAL,
                                   'blocks': []}]
        if result['verdict'] != 'block':
            def text_values(value):
                if isinstance(value, str):
                    yield value
                elif isinstance(value, list):
                    for child in value:
                        yield from text_values(child)
                elif isinstance(value, dict):
                    for key, child in value.items():
                        if key not in ('type', 'id', 'kind', 'source') and not key.endswith(('_id', 'url')):
                            yield from text_values(child)
            text = '\n'.join(text_values(result['messages']))
            result = await self._classify(result, text, request.session_id, output=True)
        result['messages_json'] = json.dumps(result.pop('messages'), ensure_ascii=False)
        return pb.OutputVerdict(**self._finish(result, started, 'output'))

    async def Status(self, request, context):
        ready = self.classifier.ready
        return pb.StatusResponse(ok=ready, policy_version=policy()['version'],
                                 classifier='off' if not self.classifier.enabled else 'onnx' if ready else 'onnx:unavailable',
                                 llm=self.judge.enabled)


if __name__ == '__main__':
    asyncio.run(serve(rpc.add_GuardsServicer_to_server, Service(), 50055))
