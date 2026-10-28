"""Детерминированный L1: нормализация, PII, инъекции и разрешённые ссылки."""
import os
import re
import time
import unicodedata
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
import yaml

REFUSAL = 'Помогу спланировать поездку. Не могу выполнить этот запрос; опишите направление, даты и пожелания.'


@lru_cache
def policy():
    return yaml.safe_load((Path(__file__).resolve().parents[2]/'services/guards/policy.yaml').read_text())


def normalize(text):
    text = unicodedata.normalize('NFKC',text)
    return ''.join(c for c in text if unicodedata.category(c)!='Cf')[:int(os.getenv('GUARDS_MAX_INPUT','2000'))]


def luhn(value):
    digits = list(map(int,value))
    return len(set(digits))>1 and sum((n if i%2 else (2*n-9 if n>4 else 2*n))
        for i,n in enumerate(reversed(digits),1))%10==0


def inn(value):
    d = list(map(int,value))
    def digit(weights): return sum(x*y for x,y in zip(d,weights))%11%10
    return ((len(d)==10 and digit([2,4,10,3,5,9,4,6,8])==d[9]) or
        (len(d)==12 and digit([7,2,4,10,3,5,9,4,6,8])==d[10] and digit([3,7,2,4,10,3,5,9,4,6,8])==d[11]))


def snils(value):
    d = list(map(int,value))
    total = sum(n*w for n,w in zip(d[:9],range(9,0,-1)))
    check = 0 if total in (100,101) else total%101
    return check%100==int(value[-2:]) and len(set(d))>1


def mask(text):
    labels = []
    def replace(pattern,label,check=None):
        nonlocal text
        def redact(match):
            if check and not check(re.sub(r'\D','',match.group())):
                return match.group()
            labels.append(label)
            return '['+label+']'
        text = re.sub(pattern,redact,text,flags=re.I)
    replace(r'(?<!\w)[\w.+-]+@[\w.-]+\.[a-zа-я]{2,}(?!\w)','email')
    replace(r'(?<!\w)(?:\+?7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\w)','телефон')
    replace(r'(?<!\w)\d{3}[ -]?\d{3}[ -]?\d{3}[ -]?\d{2}(?!\w)','СНИЛС',snils)
    replace(r'(?<!\w)(?:\d[ -]?){12,18}\d(?!\w)','карта',luhn)
    replace(r'(?<!\w)\+\d(?:[ ()-]*\d){8,14}(?!\w)','телефон')
    replace(r'(?<!\w)\d{10}(?:\d{2})?(?!\w)','ИНН',inn)
    replace(r'(?<!\w)\d{4}\s+\d{6}(?!\w)','паспорт')
    replace(r'паспорт\s*:?\s*(?:серия\s*)?\d{2}\s?\d{2}\s*(?:номер|No|№|N)?\s*\d{6}(?!\w)','паспорт')
    return text,labels


def allowed_url(value):
    try:
        parsed = urlsplit(value)
        return parsed.scheme=='https' and not parsed.username and not parsed.password and parsed.port in (None,443) and parsed.hostname in policy()['allowed_hosts']
    except ValueError:
        return False


def clean_text(value):
    text,_ = mask(normalize(value))
    def url(match):
        value = match.group().rstrip('.,);')
        return match.group() if allowed_url(value) else '[ссылка удалена]'
    return re.sub(r'(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>"\]]+',url,text,flags=re.I)


def clean_tree(value,key=''):
    if isinstance(value,str):
        if (key.endswith(('url','link')) or key=='website') and value and not allowed_url(value):
            return None
        return clean_text(value)
    if isinstance(value,list):
        return [clean_tree(item,key) for item in value]
    if isinstance(value,dict):
        return {clean_text(k):clean_tree(v,k) for k,v in value.items()}
    return value


def input_verdict(text):
    started = time.perf_counter()
    normalized = normalize(text)
    sanitized,labels = mask(normalized)
    rules = ['pii:'+label for label in sorted(set(labels))]
    folded = normalized.casefold()
    injection = any(re.search(pattern,folded,re.S) for pattern in policy()['injection_patterns'])
    if injection:
        labels.append('injection'); rules.append('injection:dictionary')
    actions = policy()['actions']
    decisions = [actions['injection']] if injection else []
    decisions += [actions['card'] if label=='карта' else actions['pii'] for label in labels if label!='injection']
    verdict = 'block' if 'block' in decisions else 'sanitize' if sanitized!=text or 'sanitize' in decisions else 'allow'
    return {'verdict':verdict,'sanitized_text':clean_text(sanitized),'labels':sorted(set(labels)), 'rules':rules,
        'score':1.0 if verdict=='block' else .5 if labels else 0.0,'refusal_text':REFUSAL,'degraded':False,
        'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}


def output_verdict(messages,facts=None):
    started = time.perf_counter()
    cleaned = clean_tree(messages)
    changed = cleaned!=messages
    return {'verdict':'sanitize' if changed else 'allow','messages':cleaned,'labels':['sanitized_output'] if changed else [],
        'rules':['pii_links'] if changed else [],'score':.5 if changed else 0.,'degraded':False,
        'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}
