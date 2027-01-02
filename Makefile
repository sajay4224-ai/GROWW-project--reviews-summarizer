PYTHON ?= python

.PHONY: install test lint format sample-data check-llm themes check-mcp

# Public snapshot of Groww Play Store reviews (28 Sep – 20 Dec 2026), see docs/decisions.md.
SAMPLE_URL ?= https://raw.githubusercontent.com/somya-gupta0606/groww-review-intelligence/main/groww_reviews_final.csv

install:
	$(PYTHON) -m pip install -e ".[dev]"

test:
	$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

format:
	$(PYTHON) -m ruff format .
	$(PYTHON) -m ruff check --fix .

sample-data:
	mkdir -p data/raw
	curl -fsSL "$(SAMPLE_URL)" -o data/raw/groww_reviews_snapshot.csv
	@echo "Saved data/raw/groww_reviews_snapshot.csv (git-ignored)"

check-llm:  ## one real Gemini test call (needs GEMINI_API_KEY)
	$(PYTHON) -m pulse check-llm

themes:  ## discover and assign themes for the newest week (needs GEMINI_API_KEY)
	$(PYTHON) -m pulse themes

check-mcp:  ## start gmail-docs-mcp and run its pre-flight checks (writes nothing)
	$(PYTHON) -m pulse check-mcp
