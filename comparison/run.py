"""Collect balanced, single-client PostgreSQL trials on a new local cluster."""
import itertools, json, os, pathlib, platform, subprocess, sys

def run(*cmd):
    return subprocess.check_output(cmd, text=True).strip()

if not os.environ.get("PGDATA","").startswith("/tmp/bloodflow-pg.") or os.environ["PGHOST"]+"/data" != os.environ["PGDATA"]:
    raise SystemExit("Use tools/with-postgres --tcp")
version = run("psql","-XAtc","show server_version")
assert version.startswith(sys.argv[1]+".")
subprocess.run(["pgbench","-i","-s","1","postgres"],check=True)
run("psql","-X","-v","ON_ERROR_STOP=1","-c","UPDATE pgbench_accounts SET abalance=(aid*31)%100000")
run("psql","-X","-v","ON_ERROR_STOP=1","-c","VACUUM ANALYZE pgbench_accounts")
bun = ["bun","comparison/drizzle.ts"]
queries = json.loads(run(*bun,"--sql"))
os.environ.update(queries)
data = dict(postgres=version,bun=run("bun","--version"),blood=run("blood","--version"),
            platform=platform.platform(),queries=queries,trials=[])
out = pathlib.Path("build/comparison")
out.mkdir(exist_ok=True)
if os.environ.get("PAIRED") == "1":
    os.environ["ARM"] = "paired"
    lines = iter(run("./build/compare-pg").splitlines())
    for workload in queries:
        blocks = []
        for _ in range(200):
            block = {arm: json.loads(next(lines)) for arm in ("raw", "flow")}
            assert all(len(x)==1000 and min(x)>0 for x in block.values())
            blocks.append(block)
        data[workload] = blocks
    assert next(lines, None) is None
    (out / ("paired-"+sys.argv[1]+".json")).write_text(json.dumps(data))
    print(version, "paired run complete", flush=True)
    sys.exit(0)
for order in list(itertools.permutations(["raw","flow","drizzle"]))*2:
    trial = {}
    for arm in order:
        os.environ["ARM"] = arm
        output = run(*(bun if arm == "drizzle" else ["./build/compare-pg"]))
        trial[arm] = dict(zip(queries,map(json.loads,output.splitlines()),strict=True))
        assert all(len(v)==1000 and min(v)>0 for v in trial[arm].values())
    data["trials"].append(trial)
    print(version, len(data["trials"]), flush=True)
(out / (sys.argv[1]+".json")).write_text(json.dumps(data))
