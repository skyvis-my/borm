# bf_pg_tx

Use this adapter with a leased Blood PostgreSQL connection. For a portable sql.Db scope, use [bf_transactions](../transactions/scope/tx.blood).

Call begin with a positive lock timeout and transaction budget in milliseconds. It refuses nested transactions. Keep the lease until commit or rollback. Roll back on exceptions and rejected writes. A failed commit returns Unknown. Reconcile through the application before attempting another write.

Use lock_plan and hold before changing overlapping resources. A batch checks every affected count and rolls back on a mismatch. For returned rows, use query and the returned decoder. Supply a trusted table definition and enforce actor permissions in application code.

Run blood test bf_pg_tx from the repository root.

## PostgreSQL composition

Use `compose` for a statement that needs several read or write stages on the same snapshot. A `Plan` has optional named stages and a final `Body`. Each body has one operation and ordered clauses. Pass one parameter vector for all stages. The result is a `Bound` for the existing connection.

The renderer requires a nonempty filter clause on each update and delete. It checks stage and function identifiers and that the statement uses every supplied positional slot. It accepts ordinary quoted literals and identifiers. Comments, dollar quoting and multiple statements are unsupported. Keep all fragments, including targets and function argument expressions, under application control. Pass user data as parameters. PostgreSQL validates clause order, syntax and types. The caller owns tenant predicates, transaction boundaries, row expectations and authorization.
