# Third-party packages

What PrepGate installs, and under which licence. None of it is stored in this repository. uv and pnpm download it from PyPI and npm on the first start, at the versions in `engine/uv.lock`, `synth/uv.lock` and `web/pnpm-lock.yaml`. Each package brings its own licence text.

What is stored in this repository, the fonts and one button, is in `NOTICE`.

The lists cover every platform in the lock files. Your laptop gets only the ones it needs. A name with `*` stands for one package per platform. `engine/tests/test_third_party.py` compares the lists with the lock files.

## Python packages

The engine, and the generator that makes the sample files.

| Licence | Packages |
|---|---|
| Apache-2.0 | `zopfli` |
| BSD-2-Clause | `xlsxwriter` |
| BSD-3-Clause | `cssselect2`, `pycparser`, `pydyf`, `tinycss2`, `weasyprint`, `webencodings` |
| GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1 | `pyphen` |
| MIT | `brotli`, `brotlicffi`, `fonttools`, `polars`, `polars-runtime-32`, `python-calamine`, `pyyaml`, `tinyhtml5` |
| MIT-0 | `cffi` |
| MIT-CMU | `pillow` |

`pyphen` offers a choice of three licences. PrepGate uses it under MPL-1.1, unchanged.

## npm packages

The web app.

| Licence | Packages |
|---|---|
| 0BSD | `tslib` |
| Apache-2.0 | `@img/sharp-darwin-*`, `@img/sharp-freebsd-wasm32`, `@img/sharp-linux-*`, `@img/sharp-linuxmusl-*`, `@img/sharp-webcontainers-wasm32`, `@swc/helpers`, `baseline-browser-mapping`, `class-variance-authority`, `detect-libc`, `sharp` |
| Apache-2.0 AND LGPL-3.0-or-later | `@img/sharp-win32-*` |
| Apache-2.0 AND LGPL-3.0-or-later AND MIT | `@img/sharp-wasm32` |
| BSD-3-Clause | `source-map-js` |
| CC-BY-4.0 | `caniuse-lite` |
| ISC | `electron-to-chromium`, `lru-cache`, `lucide-react`, `picocolors`, `semver`, `yallist` |
| LGPL-3.0-or-later | `@img/sharp-libvips-*` |
| MIT | `@babel/*`, `@emnapi/runtime`, `@img/colour`, `@jridgewell/*`, `@next/env`, `@next/safe-image-optimization`, `@next/safe-image-optimization-*`, `@next/swc-*`, `@radix-ui/react-compose-refs`, `@radix-ui/react-slot`, `@radix-ui/utils`, `@types/node`, `@types/react`, `@types/react-dom`, `browserslist`, `client-only`, `clsx`, `convert-source-map`, `csstype`, `debug`, `escalade`, `gensync`, `js-tokens`, `jsesc`, `json5`, `ms`, `nanoid`, `next`, `node-releases`, `postcss`, `react`, `react-dom`, `scheduler`, `styled-jsx`, `tailwind-merge`, `undici-types`, `update-browserslist-db` |

`caniuse-lite` is browser support data, not code. Its licence, CC-BY-4.0, asks for credit: the data is from [caniuse.com](https://caniuse.com).

## Tools

Only for building and testing. The packages these tools need in turn are in the lock files and are not listed.

| Licence | Packages |
|---|---|
| Apache-2.0 | `typescript` |
| Apache-2.0 OR MIT | `uv_build` |
| BSD-3-Clause | `pypdf` |
| MIT | `@tailwindcss/postcss`, `@types/node`, `@types/react`, `@types/react-dom`, `eslint`, `eslint-config-next`, `jsdom`, `presidio-analyzer`, `pytest`, `ruff`, `tailwindcss`, `vitest` |
| MPL-2.0 | `axe-core` |

## From your system

Pango and HarfBuzz draw the PDF. You install them with your system's package manager. Pango is under LGPL-2.0-or-later and HarfBuzz under the Old MIT licence.
