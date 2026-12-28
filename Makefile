.PHONY: check native compat
check: native oracle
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

.PHONY: oracle
oracle:
	tools/with-postgres python3 tools/oracle.py
