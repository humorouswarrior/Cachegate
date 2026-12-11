.PHONY: up down test e2e lint demo

up:      ## start gateway + Redis
	docker compose up -d --build --wait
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
