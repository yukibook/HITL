PY ?= python3
VENV := .venv
BIN := $(VENV)/bin

.PHONY: setup run test

setup:
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -r requirements-dev.txt
	@test -f .env || (cp .env.example .env && echo ".env を作成しました。値を設定してください。")

run:
	$(BIN)/uvicorn src.server:app --host 0.0.0.0 --port 8000 --reload --reload-dir src --reload-dir static

test:
	$(BIN)/pytest -q
