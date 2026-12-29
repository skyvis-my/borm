.PHONY: check native toolchain
check: CATALOG_FLAGS = --inspect
check: native cli-check generated-check sqlite-native oracle acceptance-build catalog compound roundtrip migration-check fixtures eager host-check
	tools/negative

native: ddl
	BORM_D1_GENERATED=build/notices.sqlite.sql tools/with-postgres --tcp tools/test-native
	blood check
	blood lint
	mkdir -p build
	blood build native_example.main -o build/example
	./build/example

toolchain:
	@version=$$(blood --version) && case "$$version" in \
		"blood 0.0.25"|"blood 0.0.25 "*) ;; \
		*) echo "Borm requires Blood 0.0.25. Found $$version" >&2; exit 1 ;; \
	esac

.PHONY: checks-build acceptance-build cli-build generator-build oracle
checks-build: toolchain
	mkdir -p build
	blood build flow_checks.main -o build/flow-checks

cli-build: toolchain
	mkdir -p build
	blood build bf_cli.main -o build/borm

acceptance-build: toolchain
	mkdir -p build
	blood build bf_acceptance.main -o build/acceptance

generator-build: toolchain
	mkdir -p build
	blood build bf_gen.main -o build/generator

oracle: checks-build
	tools/with-postgres ./build/flow-checks oracle

.PHONY: catalog
catalog: toolchain ddl checks-build
	mkdir -p build
	blood build catalog.main -o build/catalog
	tools/with-postgres --tcp tools/catalog $(CATALOG_FLAGS)

.PHONY: pg-matrix
pg-matrix: cli-build acceptance-build checks-build toolchain generated-build ddl eager-build host-build
	mkdir -p build
	blood build catalog.main -o build/catalog
	blood build version_probe.main -o build/version-probe
	tools/pg-matrix

.PHONY: compound
compound: toolchain ddl checks-build
	blood build catalog.expressions.main -o build/expressions
	./build/expressions | ./build/flow-checks expressions
	mkdir -p build
	blood build catalog.compound.main -o build/compound
	./build/compound | ./build/flow-checks compound

.PHONY: ddl
ddl: toolchain
	mkdir -p build
	blood build catalog.ddl.main -o build/ddl
	BORM_FORMAT=postgres ./build/ddl >build/notices.pg.sql
	BORM_FORMAT=sqlite ./build/ddl >build/notices.sqlite.sql
	BORM_FORMAT=json ./build/ddl >build/notices.json

.PHONY: introspection
introspection: toolchain
	tools/with-postgres --tcp tools/test-native -k bf_introspect

.PHONY: d1-admin
d1-admin: ddl
	BORM_D1_GENERATED=build/notices.sqlite.sql blood test -k bf_d1kit

.PHONY: eager-build eager
eager-build: toolchain
	mkdir -p build
	blood build catalog.relations.main -o build/relations

eager: eager-build checks-build
	blood build catalog.ranked.main -o build/ranked
	./build/ranked | ./build/flow-checks ranked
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
	blood build bf_d1 $(D1_BUILD_FLAGS) --emit cdylib --target wasm32-unknown-unknown -o build/bf_d1.wasm

d1-worker: d1-wasm
	node packages/runtime/d1/js/harness.mjs

.PHONY: sqlite-native
sqlite-native: toolchain
	mkdir -p build
	blood build catalog.local.main -o build/sqlite-catalog
	./build/sqlite-catalog

.PHONY: schema-diff
schema-diff: toolchain
	tools/with-postgres --tcp tools/test-native -k bf_diff

.PHONY: migrations fixtures
.PHONY: migration-check
migrations: migration-check
	tools/with-postgres --tcp tools/test-native -k bf_migrate

migration-check: ddl acceptance-build
	tools/with-postgres --tcp ./build/acceptance migrations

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
	blood build compare_pg.run.main --release -o build/compare-run
	comparison/run
	blood build compare_pg.report.main --release -o build/compare-report
	./build/compare-report
	cat build/comparison/results.md

.PHONY: snapshots roundtrip
snapshots: roundtrip
	blood test -k bf_snapshots

roundtrip: acceptance-build
	tools/with-postgres --tcp ./build/acceptance roundtrip

.PHONY: codegen generated-build
generated-build: toolchain
	mkdir -p build
	blood build generated_probe.main -o build/generated-probe

codegen: generated-check
	blood test -k bf_gen

.PHONY: generated-check
generated-check: generated-build generator-build
	./build/generator generate --config packages/tooling/codegen/fixtures/codegen.json --check
	tools/with-postgres --tcp ./build/generated-probe

.PHONY: cli-check
cli-check: cli-build acceptance-build
	tools/test-impact
	blood build bf_cli_checks.main -o build/cli-checks
	./build/cli-checks
	tools/with-postgres --tcp tools/acceptance cli_flow

.PHONY: parity-pg
parity-pg: toolchain
	mkdir -p build
	cd comparison && bun install --frozen-lockfile --ignore-scripts
	blood build compare_pg.main --release -o build/compare-pg
	blood build compare_pg.run.main --release -o build/compare-run
	PAIRED=1 comparison/run
	blood build compare_pg.parity.main --release -o build/compare-parity
	./build/compare-parity --gate --save

.PHONY: parity-tests
parity-tests: toolchain
	blood test -k compare_pg

.PHONY: site
site: toolchain
	mkdir -p build/site
	blood build flow_site.main -o build/flow-site
	./build/flow-site >build/guide-shell.html
	python3 site/reference.py <build/guide-shell.html >build/site/guides.html
	cp site/home.html build/site/index.html
	cp site/home.css site/home.js build/site/
	./build/flow-site overview >build/site/overview.html
	cp site/docs.css site/docs.js site/highlight.js site/search.js site/query.js site/blood-compiler.js site/examples.js build/site/
	blood build flow_play --emit cdylib --target wasm32-unknown-unknown -o build/site/query.wasm
	mkdir -p build/site/docs
	./build/flow-site docs >build/site/docs/index.html.tmp
	mv build/site/docs/index.html.tmp build/site/docs/index.html

.PHONY: bench-build benchmark
bench-build: toolchain
	mkdir -p build
	blood build bf_bench.main --release -o build/bf-bench

benchmark: bench-build
	tools/with-postgres --tcp benchmarks/scripts/benchmark

.PHONY: bench-matrix bench-d1 bench-resources
.PHONY: bench-pipeline
bench-pipeline: bench-build
	rm -f build/pipeline/summary.md
	BF_BENCH_ROUNDS=$${BF_BENCH_ROUNDS:-8} benchmarks/matrix --pipeline
	python3 benchmarks/scripts/pipeline-report

bench-matrix: bench-build
	benchmarks/matrix
	blood build bf_reports.main -o build/reports
	./build/reports summary >build/workloads.md
	blood build bf_analysis.main --release -o build/analysis
	./build/analysis selftest --dir build/bench-19
	benchmarks/scripts/bench-reports

bench-d1: D1_BUILD_FLAGS = --release
bench-d1: d1-wasm
	BF_D1_TIMINGS="$(CURDIR)/build/d1-samples.json" node packages/runtime/d1/js/harness.mjs
	python3 -B testing/scripts/d1_timings.py build/d1-samples.json >build/d1-summary.json

bench-resources: toolchain
	mkdir -p build
	blood build bf_reports.main -o build/reports
	./build/reports resources

.PHONY: mysql-native
mysql-native: toolchain
	mkdir -p build
	blood build mysql_example.main -o build/mysql-example
	tools/with-mysql ./build/mysql-example

.PHONY: mysql-migrations
mysql-migrations: cli-build
	tools/with-mysql packages/tooling/cli/tests/mysql/migrations
	tools/with-mysql packages/tooling/cli/tests/mysql/diff

.PHONY: mysql-push
mysql-push: cli-build
	tools/with-mysql packages/tooling/cli/tests/mysql/push
	tools/with-mysql packages/tooling/cli/tests/mysql/push-recovery

.PHONY: prepare-check dialect-matrix matrix-tests
prepare-check: toolchain
	tools/test-prepare

matrix-tests:
	python3 -B -m unittest discover -s testing/scripts

dialect-matrix:
	python3 -B testing/scripts/dialect_matrix.py $(MATRIX_FLAGS)

.PHONY: cert-d1 cert-sqlite cert-mysql
cert-d1: cli-build d1-wasm generated-check
	workerd --version
	tools/cert-d1

cert-sqlite: toolchain
	python3 -B testing/scripts/cert_sqlite.py

cert-mysql: generator-build
	build/generator generate --group lite --tables packages/tooling/codegen/fixtures/blog.tables.json --queries packages/tooling/codegen/fixtures/lite.queries.json --out build/cert-mysql --mysql
	tools/with-mysql tools/cert-mysql

# Serialize the benchmarks so compilation and certification do not compete with timing.
.PHONY: certify-local
certify-local:
	$(MAKE) matrix-tests
	$(MAKE) dialect-matrix
	$(MAKE) bench-matrix
	$(MAKE) bench-d1
	tools/local-evidence

.PHONY: chaos chaos-pg chaos-sqlite
chaos: chaos-pg
	$(MAKE) chaos-sqlite
	$(MAKE) mysql-native
	$(MAKE) d1-worker

chaos-pg: bench-build
	benchmarks/matrix --chaos

chaos-sqlite: toolchain
	BLOOD_NO_VERDICT_CACHE=1 blood test -k bf_sqlite

.PHONY: pool-sweep
pool-sweep: bench-build
	mkdir -p build/pools
	blood build mysql_example.load.main --release -o build/mysql-load
	blood build catalog.load.main --release -o build/sqlite-load
	benchmarks/matrix --load
	tools/with-mysql benchmarks/scripts/load-mysql
	benchmarks/scripts/load-sqlite
	BF_D1_LOAD=1 $(MAKE) d1-worker

.PHONY: pool-mixed
pool-mixed:
	mkdir -p build/mixed
	BF_MIXED=1 $(MAKE) pool-sweep

.PHONY: pool-mixed-verify
pool-mixed-verify:
	BF_POOL_PROFILE=packages/runtime/adapters/mixed-pools.json $(MAKE) pool-mixed

.PHONY: bench-stream-rss
bench-stream-rss: toolchain
	mkdir -p build
	blood build bf_stream.main --release -o build/bf-stream
	tools/with-postgres --tcp ./benchmarks/scripts/stream-rss
