from decimal import Decimal
from common.facts import booking_urls, grounded_text, money_values, unsupported_money


def test_money_values_include_budget_offers_and_bundle_differences():
    facts = {'brief': {'budget_rub': 150_000}, 'bundles': [
        {'total_rub': 125_000, 'items': [{'price_rub': 25_000}]},
        {'total_rub': 120_800}]}
    assert {Decimal(150_000), Decimal(125_000), Decimal(25_000), Decimal(4_200)} <= money_values(facts)
    assert unsupported_money('Поездом на 4 200 ₽ дешевле. Бюджет 150 000 руб.', facts) == []
    assert unsupported_money('Цена 125 000,99 RUB', facts) == []
    assert unsupported_money('Цена 125 001,01 ₽', facts) == [Decimal('125001.01')]
    assert unsupported_money('Рейс SU 1234, 14.11, вода 26 °C', facts) == []


def test_grounding_preserves_verified_sentences_and_exact_offer_link():
    url = 'https://aviasales.ru/search?a=1&currency=RUB'
    facts = {'bundles': [{'total_rub': 12_500, 'items': [{'booking_url': url}]}]}
    assert booking_urls(facts) == {url}
    assert grounded_text('Цена 12 500 ₽. Прямой рейс.', facts) == 'Цена 12 500 ₽. Прямой рейс.'
    assert grounded_text('Ссылка '+url, facts) == 'Ссылка '+url
    for delta in (2, 99, 1_000):
        assert grounded_text(f'Цена {12_500+delta} ₽. Прямой рейс.', facts) == 'Прямой рейс.'


def test_money_ignores_non_finite_and_boolean_data():
    assert money_values({'budget_rub': True, 'price_rub': 'NaN', 'other': 12_500}) == set()


def test_full_money_token_keeps_sign_and_grouped_thousands():
    facts={'bundles':[{'total_rub':12500}]}
    assert Decimal(0) not in money_values(facts)
    for value in ('999,000','999.000','999 000','-12 500','−12 500','- 12 500','999_000','1e6','12.5000'):
        assert unsupported_money('Цена '+value+' ₽.',facts),value
        assert grounded_text('Цена '+value+' ₽. Прямой рейс.',facts)=='Прямой рейс.'
    for value in ('12,500','12.500','12,500.50','12.500,50','12 500,50','+12 500'):
        assert unsupported_money('Цена '+value+' ₽.',facts)==[],value


def test_currency_prefix_and_short_money_units_are_grounded():
    facts={'bundles':[{'total_rub':12500}]}
    for value in ('₽999000','RUB 999,000','999 тыс. ₽','1 млн руб.','RUB 1e6','-₽12 500','− RUB 12500'):
        assert unsupported_money('Цена '+value+'.',facts),value
    for value in ('₽12 500','RUB 12,500','12,5 тыс. ₽','12.5k RUB'):
        assert unsupported_money('Цена '+value+'.',facts)==[],value


def test_money_grounding_survives_abbreviations_and_line_wraps():
    facts={'bundles':[{'total_rub':12500}]}
    for value in ('999 тыс. ₽','999 млн. руб.','999\n000 ₽','RUB 999 тыс.','RUB 12. 1'):
        assert grounded_text('Цена '+value+'. Прямой рейс.',facts)=='Прямой рейс.',value
    for value in ('12,5 тыс. ₽','12\n500 ₽'):
        text='Цена '+value+'. Прямой рейс.'
        assert grounded_text(text,facts)==text
