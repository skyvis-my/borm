# Building the website

Run `make site` from the checkout root with Python 3.9+, Pandoc 3.8+ and Blood 0.0.27 on PATH.
Serve `build/site/` over HTTP. Open the root for the homepage, `guides.html` for the [guides](templates/guide.txt),
or `overview.html` for the animated overview. Benchmark results are under Performance results in the guides.
The older `docs/` URLs redirect to the corresponding guide.

Run `node apps/site/tests/test-guides.mjs` after building to check guide navigation.
Each address fragment selects an article with or without scripts.

The [Blood generator](main.blood) renders
the [documentation shell](templates/docs.html) and [overview](templates/template.html).
The reference build renders the benchmark reports directly from Markdown.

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
