BLOOD ?= $(if $(wildcard .tools/blood),$(CURDIR)/.tools/blood,blood)
BIN := out/bmpeg

.PHONY: build test
build:
	"$(BLOOD)" pkg fetch
	"$(BLOOD)" check
	mkdir -p out
	"$(BLOOD)" build --frozen app.main --release -o $(BIN)
	@if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && command -v python3 >/dev/null; then \
		python3 tools/benchmark.py --record-build $(BIN); \
	fi

test: build
	"$(BLOOD)" lint
	BLOOD="$(BLOOD)" sh mkvread/tests/run.sh --release --frozen
	BLOOD="$(BLOOD)" sh mkvwrite/tests/run.sh
	python3 tests/e2e.py $(BIN)

.PHONY: benchmark benchmark-live progress progress-live progress-check
benchmark: build
	python3 tools/benchmark.py $(BIN) docs/benchmarks.json
	python3 tools/progress.py

benchmark-live:
	python3 tools/benchmark.py --if-current $(BIN) out/benchmarks.json
	python3 tools/progress.py --live --measurements out/benchmarks.json

progress:
	python3 tools/progress.py

progress-live:
	python3 tools/progress.py --live

progress-check:
	python3 tools/progress.py --check
	python3 tests/progress.py
	python3 -B tests/benchmark.py
