.PHONY: all check check-full check-plan clean coverage format lint quality-audit release test validate

BASE ?= origin/devel

all: lint coverage
	$(MAKE) clean
	$(MAKE) validate

format:
	ruff check --fix custom_components scripts tests
	ruff format custom_components scripts tests

lint:
	ruff format --check custom_components scripts tests
	ruff check custom_components scripts tests
	mypy
	PYTHONPATH=. pylint --errors-only --recursive=y custom_components scripts tests

quality-audit:
	PYTHONDONTWRITEBYTECODE=1 python -m scripts.quality_audit run --baseline-ref origin/main

test:
	USE_REAL_HOMEASSISTANT=0 pytest --ignore=tests/homeassistant

coverage:
	USE_REAL_HOMEASSISTANT=0 pytest --ignore=tests/homeassistant \
		--cov=custom_components/allpowers_ble \
		--cov-branch \
		--cov-report=term-missing \
		--cov-report=xml

validate:
	python scripts/validate_repository.py

check-plan:
	GIT_CONFIG_GLOBAL=/dev/null PYTHONDONTWRITEBYTECODE=1 python -m scripts.validate_changes --base "$(BASE)" --plan

check:
	GIT_CONFIG_GLOBAL=/dev/null PYTHONDONTWRITEBYTECODE=1 python -m scripts.validate_changes --base "$(BASE)" --run

check-full:
	GIT_CONFIG_GLOBAL=/dev/null PYTHONDONTWRITEBYTECODE=1 python -m scripts.validate_changes --base "$(BASE)" --full --run

release:
	python scripts/build_release.py --clean

clean:
	rm -rf .coverage .coverage.* .coverage-metadata.*.json .mypy_cache .pytest_cache .ruff_cache \
		__pycache__ dist htmlcov coverage*.xml junit*.xml
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
