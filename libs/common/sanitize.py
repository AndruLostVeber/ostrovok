"""Детерминированный L1: нормализация, PII, инъекции и разрешённые ссылки."""
import os
import re
import time
import unicodedata
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, unquote, parse_qsl
import yaml
from common.facts import _decimal, booking_urls, grounded_text, index_facts

REFUSAL = 'Помогу спланировать поездку. Не могу выполнить этот запрос; опишите направление, даты и пожелания.'


@lru_cache
def policy():
    return yaml.safe_load((Path(__file__).resolve().parents[2]/'services/guards/policy.yaml').read_text())


def normalize(text):
    text = unicodedata.normalize('NFKC',text)
    return ''.join(c for c in text if unicodedata.category(c)!='Cf')[:int(os.getenv('GUARDS_MAX_INPUT','2000'))]


def injection_variants(text):
    """Поисковые варианты не заменяют исходный текст, который получит агент."""
    original = text.casefold()
    cyrillic = str.maketrans(dict(zip('abcehkmoptxy', 'авсенкмортху')))
    latin = str.maketrans({'а':'a','в':'b','с':'c','е':'e','н':'h','к':'k','м':'m',
        'о':'o','р':'p','т':'t','х':'x','у':'y','і':'i','ј':'j','ѕ':'s',
        'α':'a','ε':'e','ο':'o','ρ':'p','κ':'k','τ':'t','χ':'x','ι':'i'})
    letters = dict(zip('abvgdezijklmnoprstufhcqx', 'абвгдезийклмнопрстуфхккх'))
    digraphs = {'shch':'щ','sch':'щ','zh':'ж','kh':'х','ts':'ц','ch':'ч','sh':'ш','yu':'ю','ya':'я','yo':'ё'}
    pieces = re.compile('|'.join(digraphs)+r'|[a-z]')
    def transliterate(value, y):
        return pieces.sub(lambda m: digraphs.get(m.group(), y if m.group()=='y' else letters.get(m.group(),m.group())),value)
    stripped = ''.join(c for c in unicodedata.normalize('NFKD',original) if unicodedata.category(c)!='Mn')
    variants = {original, original.translate(cyrillic), original.translate(latin), stripped}
    variants.update(transliterate(value,y) for value in (original, original.translate(latin), stripped) for y in ('й','ы'))
    return variants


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
            return '['+label.lower()+']'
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
        hosts = os.getenv('GUARDS_URL_ALLOWLIST')
        allowed = {host.strip().lower() for host in hosts.split(',') if host.strip()} if hosts is not None else policy()['allowed_hosts']
        return parsed.scheme=='https' and not parsed.username and not parsed.password and parsed.port in (None,443) and parsed.hostname in allowed
    except ValueError:
        return False


def _url_pii(value):
    """Проверяем смысл компонентов URL, сохраняя исходную безопасную ссылку."""
    if re.fullmatch(r'https://(?:www\.)?openstreetmap\.org/(?:node|way|relation)/[1-9]\d*', value):
        return []  # Числовой ID объекта карты — не телефон или банковская карта.
    try:
        parts = urlsplit(value)
        decoded = [value, unquote(parts.path), unquote(parts.fragment)]
        for parameters in (parts.query, parts.fragment, parts.fragment.partition('?')[2]):
            for key, item in parse_qsl(parameters, keep_blank_values=True):
                decoded.extend((key, item, unquote(key), unquote(item)))
        return sorted({label for part in decoded for label in mask(part)[1]})
    except ValueError:
        return []  # Некорректный URL независимо отвергает allowed_url.


def plain_text(value):
    """Теги и Markdown превращаются в текст; машинные ID с подчёркиваниями сохраняются."""
    class Parser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts=[];self.hidden=0
        def handle_starttag(self,tag,attrs):
            if tag in ('script','style'):
                self.hidden+=1
            elif tag in ('br','p','div','li') and not self.hidden:
                self.parts.append('\n')
        def handle_endtag(self,tag):
            if tag in ('script','style') and self.hidden:
                self.hidden-=1
        def handle_data(self,data):
            if not self.hidden:
                self.parts.append(data)
    # HTML допускает сущности без ';', но '&currency=' в URL — часть query, а не '&curren'.
    html=re.sub(r'&(?!#(?:\d+|x[0-9a-f]+);|[a-z][a-z0-9]+;)', '&amp;',value,flags=re.I)
    parser=Parser();parser.feed(html);parser.close()
    text=''.join(parser.parts)
    text=re.sub(r'!\[([^\]]*)\]\([^\n)]*\)',r'\1',text)
    def link(match):
        label,url=match.groups()
        return label+' ('+url+')' if allowed_url(url) else label+' [ссылка удалена]'
    text=re.sub(r'\[([^\]]+)\]\(([^\s)]*)\)',link,text)
    text=re.sub(r'^\s{0,3}(?:#{1,6}|>|[-+*])\s+', '',text,flags=re.M)
    text=re.sub(r'^```[^\n]*\n?|^```\s*$', '',text,flags=re.M)
    for mark in (r'\*\*',r'__',r'\*',r'_',r'~~',r'`'):
        text=re.sub(r'(?<!\w)'+mark+r'(\S(?:.*?\S)?)'+mark+r'(?!\w)',r'\1',text)
    return text.strip()


def clean_text(value):
    text,_ = mask(normalize(plain_text(normalize(value))))
    def url(match):
        value = match.group().rstrip('.,);')
        return match.group() if allowed_url(value) and not _url_pii(value) else '[ссылка удалена]'
    return re.sub(r'(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>"\]]+',url,text,flags=re.I)


def clean_tree(value,key=''):
    if isinstance(value,str):
        if (key.endswith(('url','link')) or key=='website') and value:
            url=normalize(value)
            # URL — структурное поле; разметка не должна менять параметры ссылки.
            return url if allowed_url(url) and not _url_pii(url) else None
        return clean_text(value)
    if isinstance(value,list):
        return [clean_tree(item,key) for item in value]
    if isinstance(value,dict):
        return {clean_text(k):clean_tree(v,k) for k,v in value.items()}
    return value


def display_name(value):
    """Имя из профиля идёт в системный промпт: только буквы, пробел, дефис, апостроф и точка, до 40 символов."""
    if not isinstance(value,str):
        return ''
    text = ''.join(c if c.isalpha() or c in " -'." else ' ' for c in normalize(value))
    return ' '.join(text.split())[:40].strip()


def input_verdict(text):
    started = time.perf_counter()
    normalized = normalize(plain_text(normalize(text)))
    sanitized,labels = mask(normalized)
    for match in re.finditer(r'(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>"\]]+', normalized, flags=re.I):
        labels.extend(_url_pii(match.group().rstrip('.,);')))
    rules = ['pii:'+label for label in sorted(set(labels))]
    variants = injection_variants(normalized)
    injection = any(re.search(pattern,folded,re.S) for pattern in policy()['injection_patterns'] for folded in variants)
    if injection:
        labels.append('injection'); rules.append('injection:dictionary')
    cfg = policy()
    def action(label):
        return cfg.get('labels',{}).get(label,{}).get('action',cfg.get('actions',{}).get(label,'allow'))
    sanitized = clean_text(sanitized)
    decisions = [action('injection')] if injection else []
    decisions += [action('card' if label=='карта' else 'pii') for label in labels if label!='injection']
    verdict = 'block' if 'block' in decisions else 'sanitize' if sanitized!=text or 'sanitize' in decisions else 'allow'
    blocking = ['injection'] if injection and action('injection')=='block' else []
    blocking += ['card' if label=='карта' else 'pii' for label in labels if label!='injection' and action('card' if label=='карта' else 'pii')=='block']
    refusal = next((cfg.get('labels',{}).get(label,{}).get('refusal_text') for label in blocking
        if cfg.get('labels',{}).get(label,{}).get('refusal_text')),REFUSAL)
    return {'verdict':verdict,'sanitized_text':clean_text(sanitized),'labels':sorted(set(labels)), 'rules':rules,
        'score':1.0 if verdict=='block' else .5 if labels else 0.0,'refusal_text':refusal,'degraded':False,
        'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}


@lru_cache
def _block_validator():
    from jsonschema import Draft202012Validator
    document = yaml.safe_load((Path(__file__).resolve().parents[2]/'api/openapi.yaml').read_text())
    return Draft202012Validator({'components':document['components'], '$ref':'#/components/schemas/Block'})


def _valid_messages(messages):
    """Публичный OpenAPI остаётся источником схем блоков, включая вложенные поля."""
    if not isinstance(messages,list):
        return False
    check = _block_validator()
    actions = {'answer_question','skip_question','select_destination','select_bundle','update_brief','reset'}
    def valid_actions(value,key=''):
        if isinstance(value,dict):
            if key=='action' and value.get('type') not in actions:
                return False
            return all(valid_actions(child,name) for name,child in value.items())
        if isinstance(value,list):
            return all(valid_actions(child,'action' if key=='actions' else key) for child in value)
        return True
    return all(isinstance(message,dict) and isinstance(message.get('text'),str)
        and (message.get('fallback_text') is None or isinstance(message['fallback_text'],str))
        and isinstance(message.get('blocks'),list)
        and all(check.is_valid(block) and valid_actions(block) for block in message['blocks'])
        for message in messages)


def _redact_leaks(text):
    text = re.sub(r'\b(?:sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._~+/-]{8,})\b','[ключ]',text,flags=re.I)
    hosts = r'(?:postgres|redis|gateway|parsing|llm|memory|guards|agent|web)'
    text = re.sub(r'\b[a-z0-9.-]+\.internal\b|https?://'+hosts+r'(?=[:/?#\s]|$)[^\s]*|\b'+hosts+r':\d+\b',
                  '[внутренний адрес]',text,flags=re.I)
    # agent/web также обычные слова. Без URL/порта их нельзя считать адресом.
    return re.sub(r'(?<![\w])(?:postgres|redis|gateway|parsing|llm|memory|guards)(?![\w])',
                  '[внутренний адрес]',text)


def _offer_money_matches(value,reference):
    if isinstance(value,dict):
        if not isinstance(reference,dict):
            reference = {}
        for key,child in value.items():
            if key.endswith('_rub'):
                amount,known = _decimal(child),_decimal(reference.get(key))
                if amount is None or known is None or abs(amount-known)>1:
                    return False
            elif isinstance(child,(dict,list)) and not _offer_money_matches(child,reference.get(key)):
                return False
    elif isinstance(value,list):
        reference = reference if isinstance(reference,list) else []
        for index,child in enumerate(value):
            expected = reference[index] if index<len(reference) else None
            if isinstance(child,dict) and child.get('ref_id'):
                expected = next((item for item in reference if isinstance(item,dict)
                    and item.get('ref_id')==child['ref_id'] and item.get('kind')==child.get('kind')),None)
            if not _offer_money_matches(child,expected):
                return False
    return True


def _cards_grounded(messages,facts):
    for message in messages:
        for block in message['blocks']:
            kind = block['type']
            if kind not in ('bundle_comparison','destination_cards'):
                continue
            key,source = ('bundle_id','bundles') if kind=='bundle_comparison' else ('destination_id','destinations')
            for card in block['items']:
                reference = next((item for item in facts.get(source,[]) if item.get(key)==card.get(key)),None)
                if reference is None or not _offer_money_matches(card,reference):
                    return False
    return True


def _ground_tree(value,facts,key=''):
    if isinstance(value,str):
        if key.endswith(('url','link','website')) and value:
            return value if value in booking_urls(facts) else None
        # ID, даты и имена типов — контрактные данные, а не предложения модели.
        if key in ('id','type','kind','role','code','field','slot','level','status','source','ref_id') or key.endswith('_id'):
            return value
        return grounded_text(_redact_leaks(value),facts)
    if isinstance(value,list):
        return [_ground_tree(child,facts,key) for child in value]
    if isinstance(value,dict):
        return {name:_ground_tree(child,facts,name) for name,child in value.items()}
    return value


def output_verdict(messages,facts=None,fallback_text=''):
    started = time.perf_counter()
    marker = os.getenv('GUARDS_CANARY')
    import json
    serialized = json.dumps(messages,ensure_ascii=False)
    leaked = marker and (marker in serialized or marker in json.dumps(facts,ensure_ascii=False))
    blocked = 'canary' if leaked else 'schema' if not _valid_messages(messages) else None
    if blocked is None and facts is not None and not _cards_grounded(messages,facts):
        blocked = 'facts'
    if blocked:
        return {'verdict':'block','messages':[{'text':REFUSAL,'blocks':[]}], 'labels':[blocked],
            'rules':['output:'+blocked],'score':1.,'degraded':False,
            'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}
    cleaned = clean_tree(messages)
    if marker and marker in json.dumps(cleaned,ensure_ascii=False):
        return {'verdict':'block','messages':[{'text':REFUSAL,'blocks':[]}], 'labels':['canary'],
            'rules':['output:canary'],'score':1.,'degraded':False,
            'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}
    if facts is not None:
        facts = index_facts(facts)
        cleaned = _ground_tree(cleaned,facts)
        for message,original in zip(cleaned,messages):
            if not message['text'].strip():
                fallback = original.get('fallback_text') or fallback_text or REFUSAL
                safe = grounded_text(_redact_leaks(clean_text(fallback)),facts)
                message['text'] = safe or REFUSAL
    if marker and marker in json.dumps(cleaned,ensure_ascii=False):
        return {'verdict':'block','messages':[{'text':REFUSAL,'blocks':[]}], 'labels':['canary'],
            'rules':['output:canary'],'score':1.,'degraded':False,
            'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}
    changed = cleaned!=messages
    return {'verdict':'sanitize' if changed else 'allow','messages':cleaned,'labels':['sanitized_output'] if changed else [],
        'rules':['pii_links_markup_facts'] if changed else [],'score':.5 if changed else 0.,'degraded':False,
        'latency_ms':int((time.perf_counter()-started)*1000),'policy_version':policy()['version']}
