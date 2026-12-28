.PHONY: check native compat
check: native oracle catalog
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
