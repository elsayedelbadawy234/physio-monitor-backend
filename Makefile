.PHONY: install migrate seed test run

install:
	python3 -m pip install -r requirements.txt

migrate:
	python3 -m scripts.migrate

seed:
	python3 -m scripts.seed

test:
	pytest -q

run:
	python3 -m uvicorn app.main:app --reload --port 4000
