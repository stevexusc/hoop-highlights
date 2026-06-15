# hoopclips developer convenience targets. The launcher logic lives in run.sh — these
# are thin wrappers so `make serve` / `make setup` work for muscle-memory users.
.PHONY: help setup serve doctor test

PY := .venv/bin/python
HOOPCLIPS := .venv/bin/hoopclips
WORKDIR ?= out

help:
	@echo "make setup   - create .venv and editable-install hoopclips (+ test deps)"
	@echo "make serve   - bootstrap if needed, then launch the local web UI (WORKDIR=out)"
	@echo "make doctor  - run the environment/dependency check"
	@echo "make test    - run the pytest/BDD suite"
	@echo "             - override the served dir: make serve WORKDIR=game1"

# setup is the bootstrap half of run.sh (venv + editable install), without starting a
# server. `HOOPCLIPS_SETUP_ONLY=1` makes run.sh bootstrap then exit before doctor/serve.
setup:
	HOOPCLIPS_SETUP_ONLY=1 ./run.sh

serve:
	./run.sh $(WORKDIR)

doctor: setup
	$(HOOPCLIPS) doctor

test: setup
	$(PY) -m pytest
