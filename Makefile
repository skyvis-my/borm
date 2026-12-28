.PHONY: check native toolchain
check: CATALOG_FLAGS = --inspect
check: native cli-check codegen sqlite-native oracle catalog compound introspection schema-diff snapshots migrations fixtures d1-admin eager host-check parity-tests
	tools/negative

native: toolchain
	tools/with-postgres --tcp tools/test-native
	blood check
	blood lint
	mkdir -p build
	blood build native_example.main -o build/example
	./build/example

toolchain:
	@version=$$(blood --version) && case "$$version" in \
		"blood 0.0.25"|"blood 0.0.25 "*) ;; \
		*) echo "Bloodflow requires Blood 0.0.25. Found $$version" >&2; exit 1 ;; \
	esac

.PHONY: oracle
oracle:
	tools/with-postgres python3 tools/oracle.py

.PHONY: catalog
catalog: toolchain ddl
	mkdir -p build
	blood build catalog.main -o build/catalog
	tools/with-postgres --tcp tools/catalog $(CATALOG_FLAGS)

.PHONY: pg-matrix
pg-matrix: toolchain generated-build ddl eager-build host-build
	mkdir -p build
	blood build catalog.main -o build/catalog
	blood build version_probe.main -o build/version-probe
	tools/pg-matrix

.PHONY: compound
compound: toolchain ddl
	blood build catalog.expressions.main -o build/expressions
	./build/expressions | python3 tools/expressions.py
	mkdir -p build
	blood build catalog.compound.main -o build/compound
	./build/compound | python3 tools/compound.py

.PHONY: ddl
ddl: toolchain
	mkdir -p build
	blood build catalog.ddl.main -o build/ddl
	BLOODFLOW_FORMAT=postgres ./build/ddl >build/notices.pg.sql
	BLOODFLOW_FORMAT=sqlite ./build/ddl >build/notices.sqlite.sql
	BLOODFLOW_FORMAT=json ./build/ddl >build/notices.json

.PHONY: introspection
introspection:
	tools/with-postgres python3 -m unittest discover -t . -s introspect/tests

.PHONY: d1-admin
d1-admin: ddl
	python3 -m unittest discover -s d1kit/tests -t .
	python3 -m unittest acceptance.test_d1

.PHONY: eager-build eager
eager-build: toolchain
	mkdir -p build
	blood build catalog.relations.main -o build/relations

eager: eager-build
	blood build catalog.ranked.main -o build/ranked
	./build/ranked | python3 tools/ranked.py
	tools/with-postgres --tcp tools/relations

.PHONY: host-build host-check
host-build: toolchain
	mkdir -p build
	blood build host_probe.main -o build/host-probe

host-check: host-build
	tools/with-postgres --tcp ./build/host-probe

.PHONY: d1-wasm d1-worker
d1-wasm: toolchain
	mkdir -p build
	blood build bf_d1 --emit cdylib --target wasm32-unknown-unknown -o build/bf_d1.wasm

d1-worker: d1-wasm
	node d1/js/harness.mjs

.PHONY: sqlite-native
sqlite-native: toolchain
	mkdir -p build
	blood build catalog.local.main -o build/sqlite-catalog
	./build/sqlite-catalog

.PHONY: schema-diff
schema-diff:
	tools/with-postgres python3 -m unittest discover -t . -s diff

.PHONY: migrations fixtures
migrations: ddl
	tools/with-postgres python3 -m unittest acceptance.test_migrations
	python3 -W error::ResourceWarning -m unittest discover -s migrate/tests -t .

fixtures: toolchain
	mkdir -p build
	testing/scripts/negative.sh
	blood build bf_testing.examples.onboarding.main -o build/onboarding
	blood build bf_testing.examples.d1_stand_in.main -o build/d1-stand-in
	./build/d1-stand-in
	tools/with-postgres --tcp tools/run-fixture

.PHONY: compare-pg
compare-pg: toolchain
	mkdir -p build
	cd comparison && bun install --frozen-lockfile --ignore-scripts
	blood build compare_pg.main --release -o build/compare-pg
	comparison/run
	python3 comparison/report.py
	cat build/comparison/results.md

.PHONY: snapshots
snapshots:
	python3 -I -m unittest discover -s snapshots/tests -t .
	tools/with-postgres python3 -m unittest acceptance.test_roundtrip

.PHONY: codegen generated-build
generated-build: toolchain
	mkdir -p build
	blood build generated_probe.main -o build/generated-probe

codegen: generated-build
	python3 codegen/tool/gen.py generate --config codegen/fixtures/codegen.json --check
	python3 -m unittest discover -s codegen/tool/tests
	tools/with-postgres --tcp ./build/generated-probe

.PHONY: cli-check
cli-check:
	python3 -m unittest discover -s cli/tests -t .
	tools/with-postgres --tcp tools/acceptance

.PHONY: parity-pg
parity-pg: toolchain
	mkdir -p build
	cd comparison && bun install --frozen-lockfile --ignore-scripts
	blood build compare_pg.main --release -o build/compare-pg
	PAIRED=1 comparison/run
	python3 comparison/parity.py --gate --save

.PHONY: parity-tests
parity-tests:
	python3 -m unittest comparison.test_parity

.PHONY: site
site: toolchain
	mkdir -p build/site
	blood build flow_site.main -o build/flow-site
	./build/flow-site >build/site/index.html.tmp
	mv build/site/index.html.tmp build/site/index.html
	./build/flow-site overview >build/site/overview.html
	cp site/docs.css site/docs.js site/highlight.js site/search.js site/query.js build/site/
	blood build flow_play --emit cdylib --target wasm32-unknown-unknown -o build/site/query.wasm
	mkdir -p build/site/docs
	./build/flow-site docs >build/site/docs/index.html.tmp
	mv build/site/docs/index.html.tmp build/site/docs/index.html

.PHONY: bench-build benchmark
bench-build: toolchain
	mkdir -p build
	blood build bf_bench.main --release -o build/bf-bench

benchmark: bench-build
	tools/with-postgres --tcp tools/benchmark

.PHONY: bench-matrix bench-d1 bench-resources
bench-matrix: bench-build
	benchmarks/matrix
	python3 benchmarks/summary.py >build/workloads.md
	python3 benchmarks/analysis/selftest.py --dir build/bench-19

bench-d1: d1-wasm
	BF_D1_TIMINGS="$(CURDIR)/build/d1-samples.json" node d1/js/harness.mjs

bench-resources: toolchain
	mkdir -p build
	python3 benchmarks/resources.py
