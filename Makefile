.PHONY: install build-rust lint format format-check typecheck test test-serial test-cov clean

install:
	pip install -e ".[dev,rag,mcp]"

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
