BLOOD ?= $(if $(wildcard .tools/blood),$(CURDIR)/.tools/blood,blood)
BIN := out/bmpeg

.PHONY: build test
build:
	"$(BLOOD)" pkg fetch
	"$(BLOOD)" check
	mkdir -p out
	# Keep release compilation inside small Linux cgroups. Respect explicit tuning.
	@if [ -r /sys/fs/cgroup/memory.max ] && [ "$$(cat /sys/fs/cgroup/memory.max)" -le 6442450944 ] 2>/dev/null; then \
		export BLOOD_JOBS="$${BLOOD_JOBS:-1}" BLOOD_QUERY_CACHE_MB="$${BLOOD_QUERY_CACHE_MB:-128}" RAYON_NUM_THREADS="$${RAYON_NUM_THREADS:-1}"; \
		export MALLOC_ARENA_MAX="$${MALLOC_ARENA_MAX:-1}" MALLOC_TRIM_THRESHOLD_="$${MALLOC_TRIM_THRESHOLD_:-131072}"; \
	fi; \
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
	python3 tools/benchmark.py --hd $(BIN) docs/benchmarks-hd.json
	python3 tools/progress.py
	python3 -B tools/readme.py

benchmark-live:
	python3 tools/benchmark.py --if-current $(BIN) out/benchmarks.json
	python3 tools/progress.py --live --measurements out/benchmarks.json

progress:
	python3 tools/progress.py
	python3 -B tools/readme.py

progress-live:
	python3 tools/progress.py --live

progress-check:
	python3 tools/progress.py --check
	python3 -B tools/readme.py --check
	python3 tests/progress.py
	python3 -B tests/benchmark.py
