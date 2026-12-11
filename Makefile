.PHONY: help test test-all demo bench bench-quick c gpu lib clean

help:
	@echo "make test        - correctness suite (prototype/test_loom.py)"
	@echo "make test-all    - test suite + temporal + patcher training"
	@echo "make demo        - one-command CLI demo on bundled Wikidata sample"
	@echo "make bench       - full Python benchmark (100k facts)"
	@echo "make bench-quick - smoke benchmark (12k facts)"
	@echo "make c           - C engine benchmark (1M facts)"
	@echo "make gpu         - build GPU cubin + host (auto-locates ptxas; clang/llc needed)"
	@echo "make lib         - build C library core/libloom.so for loom_fast.py"
	@echo "make clean       - remove __pycache__ and built binaries (keeps prebuilt cubin)"

test:
	python3 prototype/test_loom.py
	python3 prototype/test_cli.py
	python3 prototype/test_precision.py
	python3 prototype/test_schema.py
	python3 prototype/test_reverse.py
	python3 prototype/test_batch.py
	python3 prototype/test_hard.py
	python3 prototype/test_gate.py
	python3 prototype/test_mcp.py
	python3 prototype/fuzz_test.py
	python3 prototype/test_oracle.py
	python3 prototype/test_ui.py

test-all: test lib
	python3 prototype/temporal_test.py
	python3 prototype/patcher_train.py
	python3 prototype/test_fast.py

demo:
	./loom demo

bench:
	python3 prototype/bench.py

bench-quick:
	python3 prototype/bench.py --entities 3000 --queries 400 --out results/bench_quick.json

c:
	gcc -O3 -march=native -Wall -o core/loom_bench core/loom_bench.c
	./core/loom_bench --entities 250000 --queries 200000 --regime structured

gpu:
	sh core/build.sh

lib:
	gcc -O3 -march=native -fPIC -shared -Wall -o core/libloom.so core/loomlib.c

clean:
	rm -rf prototype/__pycache__
	rm -f core/loom_bench core/gpu_bench core/libloom.so
