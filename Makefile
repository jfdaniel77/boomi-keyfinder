.PHONY: install test lint build coverage docker-build docker-run

install:
	pip install -e ".[dev]"

test:
	pytest --cov=boomi_keyfinder --cov-report=term-missing --cov-fail-under=80

coverage:
	pytest --cov=boomi_keyfinder --cov-report=html --cov-fail-under=80
	@echo "Open htmlcov/index.html for the report"

lint:
	ruff check .

build:
	python -m build

# Build the runtime image (tag: boomi-keyfinder).
docker-build:
	docker build -t boomi-keyfinder .

# Run the CLI in a throwaway container. Pass args via ARGS, e.g.:
#   make docker-run ARGS="find --key-prefix 7b9b5"
# Credentials are forwarded from your current shell environment.
docker-run:
	docker run --rm \
		-e BOOMI_ACCOUNT_ID -e BOOMI_USERNAME -e BOOMI_API_TOKEN \
		boomi-keyfinder $(ARGS)
