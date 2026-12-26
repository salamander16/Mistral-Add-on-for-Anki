# Vendored MathJax

`tex-chtml-full.js` is the MathJax 3 combined component (TeX input,
Common HTML output, all packages), copied unmodified from Anki's own
bundle (`_aqt/data/web/js/vendor/mathjax/`, same file Anki uses to render
math on cards).

- Source: MathJax 3, https://github.com/mathjax/MathJax
- License: Apache License 2.0 (see https://www.apache.org/licenses/LICENSE-2.0)
- Why vendored: the panel inlines it into the page HTML, so math renders
  offline and independently of Anki's internal web-asset URL scheme.
