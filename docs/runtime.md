# Queries and transactions

## Load related rows

Run `make eager` to exercise [eager relations](../features/load-relations/relations/README.md).
The example loads three levels in three SQL statements and applies a
separate limit to each author's posts.

## Request integration

Run `make host-check` to exercise [request scopes and ordered SQL](../features/scope-requests/integration/README.md)
with synthetic data. The native probe checks tenant isolation, notices,
timeout recovery and query results against a handwritten SQL baseline.

## Transactions

[The transaction examples](../features/run-transactions/transactions/scope/tx_tests.blood) show how to provide
`sql.Db`, `TxState.Live` and `InteractiveTx`, bind values and recover from a failed savepoint.
Provide one `TxState.Live` per database wiring and include `TxState` in helpers
that execute scoped statements or batches. Copies of a scope and queued batches
then reject writes after savepoint cleanup fails. A transaction scope also
expires at commit or rollback, even if the driver reuses its transaction ID.
Start D1 batches on the D1 binding. Exporting a transaction batch loses its
routing and raises `ExportInTx`.
Use the scope from the transaction handle for every statement in the unit of
work. Returning commits the outer transaction and failure triggers rollback.
If savepoint cleanup fails, the transaction must roll back even when the
callback catches the original error. Start a fresh transaction to retry.
D1 uses [batch submission](../features/run-transactions/transactions/statements/d1.blood) and has no interactive scope.

## PostgreSQL value decoding

Use [bf_codecs](../shared/codecs/README.md) for validated positional decoding, typed IDs,
exact numeric text, UUIDs, dates, timestamps, binary values, JSON and arrays.
