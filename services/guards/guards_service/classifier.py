"""Локальные ONNX CPU-модели. Никаких сетевых загрузок во время RPC."""
from pathlib import Path
import json
import os
import threading


class OnnxModel:
    def __init__(self, directory, kind):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.np = np
        directory = Path(directory)
        config = json.loads((directory / 'config.json').read_text())
        self.labels = {int(key): value for key, value in config['id2label'].items()}
        self.kind = kind
        expected = {'SAFE', 'INJECTION'} if kind == 'injection' else {'non-toxic', 'insult', 'obscenity', 'threat', 'dangerous'}
        if set(self.labels.values()) != expected:
            raise ValueError('Unexpected classifier labels')
        self.tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=512, stride=64)
        self.lock = threading.Lock()
        options = ort.SessionOptions()
        options.intra_op_num_threads = int(os.getenv('GUARDS_ONNX_THREADS', '2'))
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self.session = ort.InferenceSession(str(directory / 'model.onnx'), sess_options=options,
                                           providers=['CPUExecutionProvider'])
        self.inputs = {value.name for value in self.session.get_inputs()}
        if not self.inputs <= {'input_ids', 'attention_mask', 'token_type_ids'}:
            raise ValueError('Unexpected ONNX inputs')
        self.score('Отпуск у моря')  # startup, outside request latency; validates actual graph.

    def score(self, text):
        np = self.np
        with self.lock:
            encoding = self.tokenizer.encode(text)
            windows = [encoding, *encoding.overflowing]
            scores = []
            for item in windows:
                data = {'input_ids': [item.ids], 'attention_mask': [item.attention_mask],
                        'token_type_ids': [item.type_ids]}
                logits = np.asarray(self.session.run(None, {name: np.asarray(data[name], dtype=np.int64)
                                                           for name in self.inputs})[0])[0]
                if logits.shape != (len(self.labels),) or not np.isfinite(logits).all():
                    raise ValueError('Invalid classifier logits')
                if self.kind == 'injection':
                    probs = np.exp(logits - logits.max()); probs /= probs.sum()
                    score = probs[next(key for key, value in self.labels.items() if value == 'INJECTION')]
                else:
                    probs = 1 / (1 + np.exp(-np.clip(logits, -80, 80)))
                    by_label = {self.labels[key]: value for key, value in enumerate(probs)}
                    # Aggregation prescribed by the original MIT model card.
                    score = 1 - by_label['non-toxic'] * (1 - by_label['dangerous'])
                scores.append(float(score))
            return max(scores)


class Classifier:
    def __init__(self):
        self.enabled = os.getenv('GUARDS_CLASSIFIER', 'off') == 'onnx'
        self.models = {}
        self.error = False
        if os.getenv('GUARDS_CLASSIFIER', 'off') not in ('off', 'onnx'):
            raise ValueError('GUARDS_CLASSIFIER must be off or onnx')
        if self.enabled:
            for kind in ('injection', 'toxicity'):
                try:
                    self.models[kind] = OnnxModel(os.environ['GUARDS_' + kind.upper() + '_MODEL'], kind)
                except Exception:
                    # Do not log exception text: file paths and runtime messages may contain input.
                    self.error = True

    @property
    def ready(self):
        return not self.enabled or len(self.models) == 2 and not self.error

    def score(self, text, *, output=False):
        scores = {}
        degraded = self.error
        for label, model in self.models.items():
            if output and label != 'toxicity':
                continue
            try:
                scores[label] = model.score(text)
            except Exception:
                degraded = True
        return scores, degraded
