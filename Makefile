BLOOD ?= $(if $(wildcard .tools/blood),$(CURDIR)/.tools/blood,blood)
BIN := out/bmpeg

.PHONY: build test
build:
	"$(BLOOD)" pkg fetch
	"$(BLOOD)" check
	mkdir -p out
	"$(BLOOD)" build --frozen app.main --release -o $(BIN)

test: build
	"$(BLOOD)" lint
	BLOOD="$(BLOOD)" sh mkvread/tests/run.sh --release --frozen
	BLOOD="$(BLOOD)" sh mkvwrite/tests/run.sh
	python3 tests/e2e.py $(BIN)

.PHONY: progress progress-live progress-check
progress:
	python3 tools/progress.py

progress-live:
	python3 tools/progress.py --live

progress-check:
	python3 tools/progress.py --check
	python3 tests/progress.py
