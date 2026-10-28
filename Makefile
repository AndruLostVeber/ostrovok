MONTHS ?= $(shell date +%Y-%m)
EVAL_MODE ?= rules

.PHONY: up down logs dev mock test climate flights examples contracts eval

up:            ## всё одной командой, как у жюри
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

dev:           ## с открытыми портами 18000/18001/18002
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build

mock:          ## интерфейс на заготовках, без агента
	AGENT_MODE=mock docker compose up --build

test:          ## прогнать все тесты в одноразовом контейнере, локальный python не нужен
	docker run --rm -v "$(PWD)":/repo:ro -w /repo python:3.12.15-slim-bookworm \
		sh -c 'pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider'

climate:       ## пересобрать климатические нормы из Open-Meteo
	python data/build_climate.py

flights:       ## собрать реальные цены на перелёты (нужен AVIASALES_TOKEN)
	python data/build_flights.py --origins MOW,LED --all-destinations --months $(MONTHS)

examples:      ## записать примеры ходов агента (нужен make dev)
	python ml/scripts/record_examples.py

contracts:     ## проверить примеры по api/*.yaml
	python scripts/check_contracts.py

eval:          ## метрики на 45 обычных запросах; LLM включается явно EVAL_MODE=both
	python ml/eval/run_eval.py --mode $(EVAL_MODE)
