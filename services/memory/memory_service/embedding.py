"""Deterministic local lexical embedding v1, not a remote semantic model."""
import hashlib
import json
import math
import re

DIMENSIONS = 64
VERSION = 'local-hash-64-v1'


def embedding(brief):
    vector = [0.0] * DIMENSIONS
    # Include keys to distinguish adults=2 from nights=2, plus readable values.
    def tokens(value, path=''):
        if isinstance(value, dict):
            for key in sorted(value):
                if key not in {'assumptions', 'missing'}:
                    yield from tokens(value[key], str(key))
        elif isinstance(value, list):
            for item in value:
                yield from tokens(item, path)
        elif value is not None:
            for token in re.findall(r'[\w]+', str(value).casefold()):
                yield path + ':' + token
    for token in tokens(brief):
        digest = hashlib.sha256(token.encode()).digest()
        vector[int.from_bytes(digest[:4], 'big') % DIMENSIONS] += 1 if digest[4] & 1 else -1
    norm = math.sqrt(sum(x*x for x in vector))
    return [x/norm for x in vector] if norm else vector


def literal(vector):
    return json.dumps(vector, separators=(',', ':'))
