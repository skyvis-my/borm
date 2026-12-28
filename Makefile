.PHONY: check native compat
check: native oracle catalog compound
	tools/negative

native:
	blood test
	blood check
	blood lint
	mkdir -p build
	blood build native_example.main -o build/example
	./build/example

compat:
	tools/compat
	tools/compat-catalog

.PHONY: oracle
oracle:
	tools/with-postgres python3 tools/oracle.py

.PHONY: catalog
catalog:
	mkdir -p build
	blood build catalog.main -o build/catalog
	tools/with-postgres --tcp tools/catalog

.PHONY: pg-matrix
pg-matrix:
	mkdir -p build
	blood build catalog.main -o build/catalog
	blood build version_probe.main -o build/version-probe
	tools/pg-matrix

.PHONY: compound
compound:
	mkdir -p build
	blood build catalog.compound.main -o build/compound
	./build/compound | python3 tools/compound.py
