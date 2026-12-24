BLOOD ?= $(if $(wildcard .tools/blood),$(CURDIR)/.tools/blood,blood)
BIN := out/bloodmpeg

.PHONY: build test
build:
	"$(BLOOD)" check
	mkdir -p out
	"$(BLOOD)" build --frozen app.main --release -o $(BIN)

test: build
	"$(BLOOD)" lint
	BLOOD="$(BLOOD)" sh mkvread/tests/run.sh --release --frozen
	python3 tests/e2e.py $(BIN)
