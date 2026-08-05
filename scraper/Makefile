.PHONY: setup run test doctor clean
VENV := .venv/bin

setup:      ## install everything + write recipes.yml
	./setup.sh

run:        ## run every enabled recipe
	$(VENV)/scrape run

export:     ## run recipes and write CSVs into exports/
	$(VENV)/scrape run --export

test:
	$(VENV)/python -m pytest -q

doctor:
	$(VENV)/scrape doctor

clean:
	rm -rf __pycache__ */__pycache__ .pytest_cache *.egg-info
