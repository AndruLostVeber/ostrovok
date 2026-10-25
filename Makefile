.PHONY: up down logs dev mock climate examples contracts eval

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

climate:       ## пересобрать климатические нормы из Open-Meteo
	python data/build_climate.py

examples:      ## записать примеры ходов агента (нужен make dev)
	python ml/scripts/record_examples.py

contracts:     ## проверить примеры по api/*.yaml
	python scripts/check_contracts.py

eval:          ## метрики агента на 25 запросах (нужен make dev и ключ GigaChat в окружении)
	python ml/eval/run_eval.py --mode both
