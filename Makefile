.PHONY: install build-rust lint format format-check typecheck test test-serial test-cov clean review review-deep

# The locked versions CI tests. Add `--extra rag` only for embedding work: it pulls torch.
install:
	uv sync --frozen --extra dev --extra mcp

build-rust:
	cargo build --manifest-path rust-scanner/Cargo.toml --release --lib
	@if [ -f rust-scanner/target/release/lib_rust.so ]; then cp rust-scanner/target/release/lib_rust.so repo2graph/_rust.so; fi
	@if [ -f rust-scanner/target/release/lib_rust.dylib ]; then cp rust-scanner/target/release/lib_rust.dylib repo2graph/_rust.so; fi
	@if [ -f rust-scanner/target/release/_rust.dll ]; then cp rust-scanner/target/release/_rust.dll repo2graph/_rust.pyd; fi

lint:
	ruff check .

format:
	ruff format .

format-check:
	ruff format --check .

typecheck:
	python -m mypy repo2graph/

# The CodeRabbit CLI (https://docs.coderabbit.ai/cli), reviewing this branch's
# commits against develop before they are pushed: the first review pass happens
# here, so GitHub only sees code that already had one. Exit 2 on a major or
# critical finding. CODERABBIT=path overrides the binary (Windows installs it to
# %LOCALAPPDATA%\Programs\coderabbit\coderabbit.exe, which is not on Git Bash's PATH).
CODERABBIT ?= coderabbit
REVIEW_BASE ?= develop
review:
	$(CODERABBIT) review --committed --base $(REVIEW_BASE) --agent --gate major

# The exhaustive pass, as the GitHub app's full review would run it; for a
# release branch, or before asking for human review of a large change.
review-deep:
	$(CODERABBIT) review --committed --base $(REVIEW_BASE) --deep --fresh --agent

# Parallel: the tests share no database, port or working directory.
test:
	pytest -q -n auto

# Serial, for diagnosing one failure: readable output and `--pdb`.
test-serial:
	pytest -q

test-cov:
	pytest -n auto --cov=repo2graph --cov-report=term-missing

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage
	find . -type d -name __pycache__ -not -path "./.venv/*" -exec rm -rf {} +
