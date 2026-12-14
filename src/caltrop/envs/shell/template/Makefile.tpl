.PHONY: venv test lint
venv:
	python3 -m venv .venv && .venv/bin/pip install -q -e '.[dev]'
test:
	python3 -m pytest
lint:
	ruff check src tests
