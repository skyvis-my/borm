# bf_pg_tx

Use this adapter with a leased Blood PostgreSQL connection. For a portable sql.Db scope, use [bf_transactions](../../transactions/scope/tx.blood).

Call begin with a positive lock timeout and transaction budget in milliseconds. It refuses nested transactions. Keep the lease until commit or rollback. Roll back on exceptions and rejected writes. A failed commit returns Unknown. Reconcile through the application before attempting another write.

Use lock_plan and hold before changing overlapping resources. A batch checks every affected count and rolls back on a mismatch. For returned rows, use query and the returned decoder. Supply a trusted table definition and enforce actor permissions in application code.

Run blood test bf_pg_tx from the repository root.
