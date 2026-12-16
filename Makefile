.PHONY: install check check-backend pre-commit

PYTHON ?= bash "$(CURDIR)/scripts/precommit-python.sh"

install:
	$(PYTHON) -m pip install -q -e ".[dev]"

pre-commit: install
	$(PYTHON) -m pre_commit install

check:
	$(PYTHON) -m ruff check backend frontend
	$(PYTHON) -m mypy
	$(PYTHON) -m pytest -q

check-backend:
	cd backend && $(PYTHON) -m ruff check .
	cd backend && $(PYTHON) -m mypy app tests
	cd backend && $(PYTHON) -m pytest -q
