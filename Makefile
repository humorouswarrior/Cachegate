.PHONY: up up-llamacpp up-ollama down test e2e lint demo

up:      ## start gateway + Redis
	docker compose up -d --build --wait
up-llamacpp: ## start with this machine's llama.cpp models (llama-server on :8080)
	docker compose -f docker-compose.yml -f docker-compose.llamacpp.yml up -d --build --wait
up-ollama: ## start with Ollama and open-source models (pulled on first start)
	docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d --build --wait
down:
	docker compose down
test:    ## unit + integration tests (needs Redis 8 on localhost:6379)
	pytest -q
lint:
	ruff check app tests && ruff format --check app tests
e2e:     ## full end-to-end run against Docker Compose
	./scripts/e2e.sh
demo:    ## generate demo traffic for the dashboard
	python3 scripts/demo_traffic.py --admin-key $$ADMIN_API_KEY
