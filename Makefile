.PHONY: install check pre-commit

install:
	python -m pip install -q -e ".[dev]"

pre-commit: install
	pre-commit install

check: install
	ruff check backend frontend
	python -m mypy
	python -m pytest -q

check-backend:
	cd backend && python -m pip install -q -e ".[dev]" && python -m mypy app tests && python -m pytest -q
