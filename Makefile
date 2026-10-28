MONTHS ?= $(shell date +%Y-%m)
TEST_IMAGE := odin-zapros-tests:core
COMPOSE_PROJECT_NAME ?= odin-zapros
TEST_PROJECT ?= odin-tests
PYTEST_ARGS ?=
EVAL_MODE ?= rules
E2E_PROJECT ?= odin-e2e
GUARDS_CORPUS ?=
GUARDS_BENIGN_HOLDOUT ?=
GUARDS_MODELS_VOLUME ?= odin-guards-models

.PHONY: up down logs dev mock test test-image proto schemas climate flights examples contracts eval guards-eval e2e
up:
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

dev:
	docker compose --profile dev -f docker-compose.yml -f docker-compose.dev.yml up --build

mock:
	AGENT_MODE=mock docker compose up --build

test-image: tests/.image-built
	@docker image inspect $(TEST_IMAGE) >/dev/null 2>&1 || docker build -q -t $(TEST_IMAGE) -f tests/Dockerfile .

tests/.image-built: tests/Dockerfile requirements-dev.txt libs/requirements.txt services/agent/requirements.txt services/agent/requirements-dev.txt services/parsing/requirements.txt services/gateway/requirements.txt services/llm/requirements.txt services/memory/requirements.txt services/guards/requirements.txt
	docker build -q -t $(TEST_IMAGE) -f tests/Dockerfile .
	touch $@

proto: test-image
	docker run --rm -v "$(CURDIR)":/repo -w /repo $(TEST_IMAGE) python scripts/generate_proto.py

schemas: proto
	docker run --rm -v "$(CURDIR)":/repo -w /repo -e PYTHONPATH=libs:services/agent $(TEST_IMAGE) python scripts/generate_schemas.py

test: proto
	docker compose --progress quiet -p $(TEST_PROJECT) --profile test up -d --wait postgres-test redis-test
	docker run --rm --network "$(TEST_PROJECT)_default" -v "$(CURDIR)":/repo -w /repo -e PYTHONPATH=libs -e DATABASE_URL=postgresql+psycopg://gateway:gateway-local@postgres-test/odin_test -e GATEWAY_DATABASE_URL=postgresql+psycopg://gateway:gateway-local@postgres-test/odin_test -e PARSING_DATABASE_URL=postgresql+psycopg://parsing:parsing-local@postgres-test/odin_test -e MEMORY_DATABASE_URL=postgresql+psycopg://memory:memory-local@postgres-test/odin_test -e MEMORY_TEST_REDIS_URL=redis://redis-test:6379/15 -e LLM_TEST_REDIS_URL=redis://redis-test:6379/15 $(TEST_IMAGE) python scripts/run_tests.py $(PYTEST_ARGS)

climate:
	python data/build_climate.py

flights:
	python data/build_flights.py --origins MOW,LED --all-destinations --months $(MONTHS)

examples: proto
	docker run --rm --network "$(COMPOSE_PROJECT_NAME)_agent-rpc" -v "$(CURDIR)":/repo -w /repo -e PYTHONPATH=libs:services/agent $(TEST_IMAGE) python services/agent/scripts/record_examples.py --agent agent:50051

contracts: proto
	docker run --rm -v "$(CURDIR)":/repo -w /repo $(TEST_IMAGE) python scripts/check_contracts.py

eval: proto
	docker run --rm --network "$(COMPOSE_PROJECT_NAME)_default" -v "$(CURDIR)":/repo -w /repo -e PYTHONPATH=libs:services/agent $(TEST_IMAGE) python services/agent/eval/run_eval.py --mode $(EVAL_MODE)

guards-eval: proto
	python3 scripts/guards_eval.py --corpus "$(GUARDS_CORPUS)" --models-volume "$(GUARDS_MODELS_VOLUME)" --image "$(TEST_IMAGE)" $(if $(GUARDS_BENIGN_HOLDOUT),--benign-holdout "$(GUARDS_BENIGN_HOLDOUT)",)

# Проект должен быть уже поднят без LLM; набор реально останавливает пять соседей.
e2e: proto
	python3 tests/e2e/run.py --project "$(E2E_PROJECT)"
