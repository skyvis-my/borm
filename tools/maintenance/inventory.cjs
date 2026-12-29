// Pass a directory containing <name>@<version>/package extracted from npm pack.
const path = require('node:path');
const fs = require('node:fs');
const output = path.join(__dirname, '..', '..', 'docs', 'inventory');
fs.mkdirSync(output, { recursive: true });
const root = path.resolve(process.argv[2]);
const ts = require(require.resolve('typescript', { paths: [root] }));
const versions = ['drizzle-orm@0.45.4','drizzle-kit@0.31.11','drizzle-orm@1.0.0-rc.6','drizzle-kit@1.0.0-rc.6'];
for (const version of versions) {
  const dir = path.join(root, version, 'package');
  const pkg = JSON.parse(fs.readFileSync(path.join(dir, 'package.json')));
  if (pkg.name + '@' + pkg.version !== version) throw Error(version);
  const entries = version.startsWith('drizzle-kit')
    ? ['index','api','api-postgres','api-sqlite','cli']
    : ['index','pg-core','sqlite-core','d1','node-postgres','pg-core/query-builders','sqlite-core/query-builders','migrator','d1/migrator','node-postgres/migrator'];
  const files = entries.map(e => [e+'.d.ts',e+'/index.d.ts'].map(f=>path.join(dir,f)).find(f=>fs.existsSync(f))).filter(Boolean);
  const program = ts.createProgram(files, {moduleResolution:ts.ModuleResolutionKind.NodeNext, module:ts.ModuleKind.NodeNext, skipLibCheck:true});
  const checker = program.getTypeChecker();
  const inventory = {};
  for (const file of files) {
    const symbol = checker.getSymbolAtLocation(program.getSourceFile(file));
    const names = checker.getExportsOfModule(symbol).map(s=>s.name).sort();
    if (!names.length) throw Error(file);
    inventory[path.relative(dir,file)] = names;
    console.log(version, path.relative(dir,file), names.length);
  }
  fs.writeFileSync(path.join(output, version + '.json'),JSON.stringify(inventory,null,2)+'\n');
}
