NAME       := srv

# Builds use Forge when it is on PATH (the buildlib forge tool installs it),
# and plain cargo otherwise.
CARGO ?= $(if $(shell command -v forge 2>/dev/null),forge,cargo)
HOST       := $(shell rustc -vV | awk '/^host:/ {print $$2}')
TARGET     ?= $(subst -unknown-linux-gnu,-unknown-linux-musl,$(HOST))
TARGET_ENV := $(shell printf '%s' "$(TARGET)" | tr '[:lower:]-' '[:upper:]_')
ifeq (,$(findstring -linux-musl,$(TARGET)))
export CARGO_TARGET_$(TARGET_ENV)_LINKER := clang
endif

.PHONY: build test lint coverage mutants-selftest mutants-diff release install

build:
	$(CARGO) build

test:
	$(CARGO) test --quiet

lint:
	CARGO_BUILD_WARNINGS=deny $(CARGO) check --all-targets --all-features

# Coverage is a report for finding unreached code, never a gate.
coverage:
	cargo llvm-cov --branch --html --output-dir .work/coverage
	cargo llvm-cov report --branch --summary-only

BASE ?= origin/main

mutants-selftest:
	python3 -B -m unittest discover -s scripts -p 'test_mutants_*.py'

mutants-diff: mutants-selftest
	python3 -B scripts/mutants_gate.py "$(BASE)"

# Builds and tests a release. On Linux both link the pinned Crabc libc.
release:
	bootstrap/buildlib-tasks tasks/build.xsh $(TARGET)

install: release
	cp target/$(TARGET)/dist/$(NAME) ~/.local/bin/$(NAME)
	@if test "$$(uname -s)" = Darwin; then \
		codesign -fs - ~/.local/bin/$(NAME); \
	fi

.PHONY: clean
clean:
	@if test -L ./target || { test -e ./target && ! test -d ./target; }; then \
	  printf '%s\n' 'make clean: ./target must be a local build directory' >&2; exit 1; \
	fi
	rm -rf -- ./target
