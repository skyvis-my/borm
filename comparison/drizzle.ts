import { SQL } from "bun";
import { drizzle } from "drizzle-orm/bun-sql";
import { integer, pgTable } from "drizzle-orm/pg-core";
import { eq, gte, sql } from "drizzle-orm";

const a = pgTable("pgbench_accounts", {id: integer("aid"), branch: integer("bid"), balance: integer("abalance")});
const b = pgTable("pgbench_branches", {id: integer("bid"), balance: integer("bbalance")});
const client = new SQL(process.env.BLOODFLOW_TEST_URL!, {max: 1, prepare: true});
const db = drizzle(client);
const key = sql.placeholder("id");
const fields = {value: sql<string>`${a.balance}::text`};
const queries = {
  point: db.select(fields).from(a).where(eq(a.id, key)),
  range: db.select(fields).from(a).where(gte(a.id, key)).orderBy(a.id).limit(sql.raw("10")),
  join: db.select({value: sql<string>`(${a.balance} + ${b.balance})::text`})
    .from(a).innerJoin(b, eq(a.branch, b.id)).where(eq(a.id, key)),
};
try {
  if (process.argv.includes("--sql")) {
    console.log(JSON.stringify(Object.fromEntries(Object.entries(queries).map(([k,q]) => [k,q.toSQL().sql]))));
  } else {
    for (const [name, query] of Object.entries(queries)) {
      const prepared = query.prepare(name);
      const samples = [];
      for (let i = 0; i < 1200; i++) {
        const id = 1 + (i * 7919) % 99990;
        const start = Bun.nanoseconds();
        const rows = await prepared.execute({id});
        const elapsed = Bun.nanoseconds() - start;
        if (rows.length !== (name === "range" ? 10 : 1)) throw Error(name);
        for (let j = 0; j < rows.length; j++)
          if (rows[j].value !== String((id+j)*31 % 100000)) throw Error(name + " value mismatch");
        if (i >= 200) samples.push(elapsed);
      }
      console.log(JSON.stringify(samples));
    }
  }
} finally { await client.close(); }
