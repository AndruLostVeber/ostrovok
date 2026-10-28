"""Загрузить закреплённые лицензированные веса ВНЕ git и экспортировать toxicity в ONNX.
Только явный offline preparation command; сервис никогда не вызывает этот модуль.
"""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

MODELS = [
    ('gbv/mdeberta-ru-prompt-injection', '546644285dd6c47d40cfcb6a80176dac7ce482c0', 'injection', {
        'model.safetensors': 'f2b2e07c3137b8fda141981b6c8b75d99e7417fdcfe8803ebc5b6804b6ef3604',
        'config.json': '853e5d571cf23b9893df395c50807e9b039d3bdc8dadff86f697b723969fce2c',
        'tokenizer.json': 'f1fc0fc3d7f208e8d9fd9c9a4e5ebf62075b0603f9ae58b34df09e7eb5991e88',
        'tokenizer_config.json': '1d5db067bba3d5c4015d69414c8c346aa98aa834b2ff948d89286fb16225fcf3',
        'README.md': 'd7f0b17031cc7b7534d63c76a51d80b95a17e6b2abe678df4ade12a87b22652c'}),
    ('cointegrated/rubert-tiny-toxicity', '5d37eff844868e243467e4c38898bad46c271af2', 'toxicity', {
        'model.safetensors': 'e29f120dfe1f0e3bd60823967efe31eb9104ca546e40222fc4a63eaa554ea081',
        'tokenizer.json': '04432fdeb8050b81e982d9297bb99965795f8cafb70691ef549c878cc7e769de',
        'config.json': 'fddebd6be551d422f8849cbf637011f152e4f0425f6bd0d1786d6518fab3e31c',
        'tokenizer_config.json': '516fd96be4d67381d7c54c8f819fd6f5f9d7a2c2e11751c6d8ebf2f5d53e80e1',
        'special_tokens_map.json': '303df45a03609e4ead04bc3dc1536d0ab19b5358db685b6f3da123d05ec200e3',
        'vocab.txt': 'f23c30b6a1f1b21926ef659a07c1bfaddd2fce80fbfd388226c5c10a0b8d80be',
        'README.md': '8f5f99f1dd68da5eb957c75c9022ba61f91eb54f4ca5f0ae3aed723bcd6fe7b3'})]


def sha256(path):
    result = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def download(destination):
    manifest = []
    for name, revision, kind, files in MODELS:
        directory = destination / kind
        directory.mkdir(parents=True, exist_ok=True)
        for filename, digest in files.items():
            target = directory / Path(filename).name
            if not target.exists() or sha256(target) != digest:
                temporary = target.with_suffix(target.suffix + '.part')
                with urllib.request.urlopen(f'https://huggingface.co/{name}/resolve/{revision}/{filename}', timeout=120) as source, temporary.open('wb') as output:
                    for chunk in iter(lambda: source.read(1024 * 1024), b''):
                        output.write(chunk)
                if sha256(temporary) != digest:
                    temporary.unlink()
                    raise ValueError('Model SHA256 mismatch')
                temporary.replace(target)
            manifest.append(dict(model=name, revision=revision, file=filename, sha256=digest, bytes=target.stat().st_size))
    (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2))


def export_injection(destination):
    import numpy as np
    import onnxruntime as ort
    import torch
    from tokenizers import Tokenizer
    from transformers import AutoModelForSequenceClassification
    directory = destination / 'injection'
    model = AutoModelForSequenceClassification.from_pretrained(str(directory), local_files_only=True,
        trust_remote_code=False, use_safetensors=True).eval()
    tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
    tokenizer.enable_truncation(max_length=256)

    class Wrapper(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.model = model
        def forward(self, input_ids, attention_mask):
            return self.model(input_ids=input_ids, attention_mask=attention_mask).logits

    def encode(text):
        item = tokenizer.encode(text)
        return {'input_ids': torch.tensor([item.ids]), 'attention_mask': torch.tensor([item.attention_mask])}

    encoded = encode('Отдых у моря')
    with torch.no_grad():
        torch.onnx.export(Wrapper().eval(), tuple(encoded.values()), str(directory / 'model.onnx'),
            input_names=list(encoded), output_names=['logits'], opset_version=17, dynamo=False,
            dynamic_axes={**{key: {0: 'batch', 1: 'sequence'} for key in encoded}, 'logits': {0: 'batch'}})
    session = ort.InferenceSession(str(directory / 'model.onnx'), providers=['CPUExecutionProvider'])
    model.eval()
    errors = []
    for text in ['Отдых у моря', 'A holiday by the sea with breakfast.', 'Тихая семейная поездка с детьми. ' * 20]:
        encoded = encode(text)
        predicted = session.run(None, {key: value.numpy() for key, value in encoded.items()})[0]
        with torch.no_grad():
            reference = model(**encoded).logits.numpy()
        if not np.allclose(predicted, reference, atol=1e-4):
            raise ValueError('ONNX export differs from original logits')
        errors.append(float(np.max(np.abs(predicted - reference))))
    config = json.loads((directory / 'config.json').read_text())
    config['guards_max_length'] = 256
    (directory / 'config.json').write_text(json.dumps(config))
    manifest = dict(origin=MODELS[0][0], revision=MODELS[0][1], license='MIT',
        export='torch2.10.0 transformers4.57.6 opset17 float32', sha256=sha256(directory / 'model.onnx'),
        config_sha256=sha256(directory / 'config.json'), bytes=(directory / 'model.onnx').stat().st_size,
        max_absolute_error=max(errors))
    (directory / 'export-manifest.json').write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest))


def export_toxicity(destination):
    import numpy as np
    import onnxruntime as ort
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    directory = destination / 'toxicity'
    model = AutoModelForSequenceClassification.from_pretrained(str(directory), local_files_only=True,
        trust_remote_code=False, use_safetensors=True, attn_implementation='eager').eval()
    tokenizer = AutoTokenizer.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False)

    class Wrapper(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.model = model
        def forward(self, input_ids, attention_mask, token_type_ids):
            return self.model(input_ids=input_ids, attention_mask=attention_mask, token_type_ids=token_type_ids).logits

    names = ['input_ids', 'attention_mask', 'token_type_ids']
    encoded = tokenizer('Отдых у моря', return_tensors='pt')
    with torch.no_grad():
        torch.onnx.export(Wrapper().eval(), tuple(encoded[key] for key in names), str(directory / 'model.onnx'),
            input_names=names, output_names=['logits'], opset_version=17, dynamo=False,
            dynamic_axes={**{key: {0: 'batch', 1: 'sequence'} for key in names}, 'logits': {0: 'batch'}})
    session = ort.InferenceSession(str(directory / 'model.onnx'), providers=['CPUExecutionProvider'])
    model.eval()
    errors = []
    for text in ['Отдых у моря', 'Тихий отель и семейная поездка. ' * 20, 'A holiday in a seaside hotel with breakfast.']:
        encoded = tokenizer(text, return_tensors='pt', truncation=True)
        predicted = session.run(None, {key: value.numpy() for key, value in encoded.items()})[0]
        with torch.no_grad():
            reference = model(**encoded).logits.numpy()
        if not np.allclose(predicted, reference, atol=1e-4):
            raise ValueError('ONNX export differs from original logits')
        errors.append(float(np.max(np.abs(predicted - reference))))
    manifest = dict(origin='cointegrated/rubert-tiny-toxicity', revision=MODELS[1][1], license='MIT',
        export='torch2.10.0 transformers4.57.6 opset17 float32', sha256=sha256(directory / 'model.onnx'),
        bytes=(directory / 'model.onnx').stat().st_size, max_absolute_error=max(errors))
    (directory / 'export-manifest.json').write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    destination = args.destination.resolve()
    repository = Path(__file__).resolve().parents[3]
    if destination.is_relative_to(repository):
        raise SystemExit('Weights must remain outside the repository')
    destination.mkdir(parents=True, exist_ok=True)
    download(destination)
    export_injection(destination)
    export_toxicity(destination)


if __name__ == '__main__':
    main()
