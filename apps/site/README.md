# Building the website

Run `make site` from the checkout root with Python 3.9+, Pandoc 3.8+, Blood 0.0.25 and `wasm-ld` on PATH.
Serve `build/site/` over HTTP. Open the root for the homepage, `guides.html` for the [guides](templates/guide.txt) and
the Blood and SQL editors, or `overview.html` for the animated overview and benchmarks.
The older `docs/` URLs redirect to the corresponding guide.

The [browser compiler](assets/blood-compiler.js) translates a subset of Blood
0.0.25 directly to WebAssembly in a fresh worker. A public function with
one `i64` argument receives each project's star count from the
[Borm SQLite adapter](play/demo.blood). A zero-argument function
runs once without a database. The SQL tab accepts a SELECT on the same sample data.

The browser supports `i64`, `bool`, local bindings, arithmetic, comparisons,
branches, loops and private helper functions declared before use. Use the
full toolchain for packages, strings, structs, effects and standard library calls.
Run `node apps/site/tests/test-play.mjs` after building to exercise the database module, then
`node apps/site/tests/test-compiler.mjs` to compare browser examples with native Blood.
`node apps/site/tests/test-guides.mjs` reads the built page and its stylesheet to check guide navigation:
the address fragment selects one article, so the first paint and every deep link work with scripts off,
and [docs.js](assets/docs.js) keeps the same article with scripts on.

The [Blood generator](main.blood) reads the benchmark reports and renders
the [documentation shell](templates/docs.html) and [overview](templates/template.html).
Verify the headline figures when replacing the reports.

GitHub Pages serves [Borm](https://skyvis-my.github.io/borm/) from the root of
the `gh-pages` branch of [skyvis-my/borm](https://github.com/skyvis-my/borm).
Publish only the static output of a clean `make site` build and `.nojekyll`.

## Update the docs

Edit [guide.txt](templates/guide.txt) for tutorials. For reference pages, edit the package
README or Markdown guide listed in [reference.py](reference.py). The build
renders these files with Pandoc, checks internal links and adds the references
to the same search index and navigation as the tutorials. Keep existing slugs
stable when changing titles. Add a related link from the relevant tutorial
when registering a page. Run `make site` and check the resulting deep link.
