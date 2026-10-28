from common.sanitize import clean_text,clean_tree,input_verdict,output_verdict


def test_html_and_markdown_are_plain_text_without_losing_ids_or_prices():
    assert clean_text('<b>Elaria</b> **отель** и _завтрак_ — 12 500 ₽')=='Elaria отель и завтрак — 12 500 ₽'
    assert clean_text('b_HRG_2026-11-14_balanced')=='b_HRG_2026-11-14_balanced'
    assert clean_text('Вода < 24 °C, цена > 10 000 ₽')=='Вода < 24 °C, цена > 10 000 ₽'
    assert clean_text('<script>личные данные</script>Отель<!-- скрыто -->')=='Отель'
    assert clean_text('# Отель\n- **Завтрак**')=='Отель\nЗавтрак'


def test_markup_links_and_encoded_pii_pass_through_same_l1():
    assert clean_text('[карта](https://openstreetmap.org/node/123)')=='карта (https://openstreetmap.org/node/123)'
    assert clean_text('[сайт](javascript:example)')=='сайт [ссылка удалена]'
    result=input_verdict('<b>Телефон</b> &#43;7 999 123-45-67')
    assert result['verdict']=='sanitize' and result['sanitized_text']=='Телефон [телефон]'
    messages=[{'text':'<b>Готово</b>: **12 500 ₽**','blocks':[]}]
    assert output_verdict(messages)['messages']==clean_tree(messages)


def test_configured_input_limit_applies_before_and_after_html_decoding(monkeypatch):
    monkeypatch.setenv('GUARDS_MAX_INPUT','20')
    assert len(input_verdict('море '*20)['sanitized_text'])<=20


def test_url_query_is_not_decoded_as_html_entities():
    url='https://www.aviasales.ru/search?a=1&currency=RUB&notfound=1'
    assert clean_text(url)==url
    assert clean_tree({'booking_url':url})=={'booking_url':url}
    assert clean_tree({'booking_url':'https://aviasales.ru/search?phone=+79991234567'})=={'booking_url':None}


def test_default_url_allowlist_matches_project_domains(monkeypatch):
    from common.sanitize import allowed_url
    monkeypatch.delenv('GUARDS_URL_ALLOWLIST', raising=False)
    assert allowed_url('https://www.travelpayouts.com/search')
    assert allowed_url('https://ostrovok.ru/hotel')
    assert not allowed_url('https://www.booking.com/hotel')
