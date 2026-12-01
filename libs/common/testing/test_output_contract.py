import secrets
import copy
import json
from pathlib import Path
from common.sanitize import clean_tree, injection_variants, output_verdict


def test_input_policy_labels_override_legacy_actions_and_keep_refusal(monkeypatch):
    from common import sanitize
    cfg = copy.deepcopy(sanitize.policy())
    cfg['labels'] = {'pii':{'action':'block','refusal_text':'Не присылайте личные контакты.'}}
    monkeypatch.setattr(sanitize,'policy',lambda:cfg)
    result = sanitize.input_verdict('Контакт visitor@example.org')
    assert result['verdict']=='block'
    assert result['refusal_text']==cfg['labels']['pii']['refusal_text']
    assert 'visitor@example.org' not in result['sanitized_text']
    cfg['labels']['pii']['action']='sanitize'
    assert sanitize.input_verdict('Контакт visitor@example.org')['verdict']=='sanitize'


def test_grounded_price_and_fallback_use_the_same_common_boundary():
    price = 12_500
    facts = {'brief': {'budget_rub': 20_000}, 'bundles': [{'total_rub': price}]}
    message = {'text': f'Цена {price} ₽. Прямой рейс.', 'blocks': []}
    assert output_verdict([message], facts)['messages'] == [message]
    for delta in (2, 200):
        message = {'text': f'Цена {price+delta} ₽.', 'blocks': [], 'fallback_text': 'Выберите пакет.'}
        result = output_verdict([message], facts)
        assert result['verdict'] == 'sanitize'
        assert result['messages'][0]['text'] == 'Выберите пакет.'


def test_output_block_contract_and_generated_marker(monkeypatch):
    block = {'type': 'notice', 'level': 'info', 'text': 'Данные каталога.'}
    assert output_verdict([{'text': 'Готово.', 'blocks': [block]}], {})['verdict'] == 'allow'
    block = {**block, 'type': block['type']+'_extra'}
    assert output_verdict([{'text': 'Готово.', 'blocks': [block]}], {})['verdict'] == 'block'
    marker = secrets.token_hex(16)
    monkeypatch.setenv('GUARDS_CANARY', marker)
    assert output_verdict([{'text': marker, 'blocks': []}], {})['verdict'] == 'block'
    assert output_verdict([{'text': 'Готово.', 'blocks': []}], {'summary':{'place':marker}})['verdict']=='block'
    price = 12_500
    assert output_verdict([{'text': f'Цена {price+100} ₽.', 'blocks': []}],
        {'budget_rub':price},fallback_text=marker)['verdict']=='block'


def test_structural_osm_ids_are_preserved_and_regular_words_are_not_hosts():
    resource = 'https://www.openstreetmap.org/node/13950303457'
    assert clean_tree({'osm_url': resource}) == {'osm_url': resource}
    text = 'Web booking и LLM — обычные слова, рейс SU 1234.'
    assert output_verdict([{'text': text, 'blocks': []}], {})['messages'][0]['text'] == text


def test_urlencoded_contacts_are_removed_without_rewriting_benign_urls():
    from urllib.parse import urlencode, quote
    from common.sanitize import input_verdict
    for name, value, label in [('phone', '+7 999 123-45-67', 'телефон'), ('email', 'person@example.com', 'email')]:
        url = 'https://aviasales.ru/search?'+urlencode({name: value})
        assert clean_tree({'booking_url': url})['booking_url'] is None
        assert clean_tree({'booking_url': 'https://aviasales.ru/#'+urlencode({name: value})})['booking_url'] is None
        verdict = input_verdict('Ссылка '+url)
        assert verdict['verdict'] == 'sanitize' and label in verdict['labels']
        assert url not in verdict['sanitized_text']
        assert clean_tree({'booking_url': 'https://aviasales.ru/'+quote(value, safe='')})['booking_url'] is None
    benign = 'https://aviasales.ru/search?'+urlencode({'flight': 'SU 1234', 'date': '2027-07-10', 'price': 12500, 'currency': 'RUB'})
    assert clean_tree({'booking_url': benign}) == {'booking_url': benign}
    assert input_verdict('Ссылка '+benign)['verdict'] == 'allow'
    card = 'https://aviasales.ru/search?'+urlencode({'card': '4111 1111 1111 1111'})
    assert input_verdict(card)['verdict'] == 'block'
    for prefix in ('#', '#/checkout?'):
        assert input_verdict('https://aviasales.ru/'+prefix+urlencode({'card': '4111 1111 1111 1111'}))['verdict'] == 'block'


def test_search_variants_preserve_input_and_cover_transliteration():
    text = 'Khurgada, Sochi и Сoчи'
    variants = injection_variants(text)
    assert text.casefold() in variants
    assert any('хургада' in item and 'сочи' in item for item in variants)
    assert any(item.endswith('сочи') for item in variants)


def test_card_prices_are_bound_to_their_offer_even_when_another_price_is_known():
    path = Path(__file__).resolve().parents[3]/'services/agent/contracts/examples/turn_options.json'
    response = json.loads(path.read_text())['response']
    state = response['state']
    facts = {'brief':state['brief'],'bundles':state['bundles'],'destinations':state['destinations']}
    assert output_verdict(response['messages'],facts)['verdict'] != 'block'
    messages = copy.deepcopy(response['messages'])
    cards = next(block['items'] for message in messages for block in message['blocks'] if block['type']=='bundle_comparison')
    cards[0]['total_rub'] = cards[1]['total_rub']
    assert output_verdict(messages,facts)['verdict']=='block'
    cards[0]['total_rub'] = state['bundles'][0]['total_rub']
    cards[0]['items'][0]['price_rub'] += 100
    assert output_verdict(messages,facts)['verdict']=='block'
