import secrets
from common.sanitize import clean_tree, injection_variants, output_verdict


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


def test_structural_osm_ids_are_preserved_and_regular_words_are_not_hosts():
    resource = 'https://www.openstreetmap.org/node/13950303457'
    assert clean_tree({'osm_url': resource}) == {'osm_url': resource}
    text = 'Web booking и LLM — обычные слова, рейс SU 1234.'
    assert output_verdict([{'text': text, 'blocks': []}], {})['messages'][0]['text'] == text


def test_search_variants_preserve_input_and_cover_transliteration():
    text = 'Khurgada, Sochi и Сoчи'
    variants = injection_variants(text)
    assert text.casefold() in variants
    assert any('хургада' in item and 'сочи' in item for item in variants)
    assert any(item.endswith('сочи') for item in variants)
