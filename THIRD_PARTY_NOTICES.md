# Third-Party Notices

This repository is released under the MIT License (see `LICENSE`). The software
depends on or bundles the third-party components listed below. Each component
remains under its own license; the notices and source pointers here are provided
so redistributors and deployers can satisfy attribution and source-availability
obligations.

## Bundled and Runtime Dependencies

| Component | Version | License | Role in this repository |
|---|---|---|---|
| `elkjs` | 0.12.0 | Dual: `EPL-2.0 OR GPL-3.0-or-later` — used here under **EPL-2.0** | Diagram and graph layout bundled in `@ns-foi/record-artifacts` |
| `vega` | 6.4.0 | BSD-3-Clause | Chart specification runtime for record artifacts |
| `vega-lite` | 6.4.3 | BSD-3-Clause | Declarative chart grammar compiled to Vega |
| `ajv` | 8.17.1 | MIT | JSON Schema validation for artifact specifications |
| `@xmldom/xmldom` | 0.9.12 | MIT | XML parsing for SVG and diagram serialization |

### Eclipse Public License 2.0 notice (`elkjs`)

`elkjs` is dual-licensed under `EPL-2.0 OR GPL-3.0-or-later`. This project
uses it under the Eclipse Public License 2.0. The unmodified `elkjs` bundle
distributed in `@ns-foi/record-artifacts` (Node package `node_modules/elkjs`,
including `lib/elk.bundled.js`) carries this notice and the upstream source
pointer:

- Upstream project: https://github.com/kieler/elkjs
- License text: https://www.eclipse.org/legal/epl-2.0/

Recipients are entitled to the corresponding source of the EPL-2.0 component
from the upstream project at the pointer above. No modifications are made to
`elkjs` in this repository. If you modify `elkjs` in a redistribution, you must
make the modified source available under EPL-2.0.

## Python Processing Dependencies

These packages are installed into a local virtual environment rather than
vendored into the repository.

| Component | Version | License | Role |
|---|---|---|---|
| `pypdfium2` | 5.16.0 | Apache-2.0 (wrapper) / BSD-3-Clause (PDFium) | PDF rasterization and composited page rendering |
| `RapidOCR` / `rapidocr_onnxruntime` | current release | Apache-2.0 | CPU optical character recognition for page text recovery |
| `OpenCV` (`opencv-python-headless`) | current release | Apache-2.0 | Image preprocessing and layout region handling |
| `Pillow` | current release | HPND (Historical Permission Notice and Disclaimer) | Image decode, crop, and AVIF encode |
| `pi_heif` / `pillow-heif` | current release | BSD-3-Clause wrapper; dynamically links `libheif` (**LGPL-3.0**) | Optional HEIF/AVIF support in Pillow |

### `libheif` / LGPL-3.0 note

`pi_heif` (`pillow-heif`) is an optional pip dependency. It is a BSD-3-Clause
wrapper that dynamically links the system `libheif` library, which is licensed
under LGPL-3.0. `libheif` is **not** statically bundled, vendored, or linked into
any source file in this repository. Installing `pillow-heif` pulls the shared
library from your platform's package set; if you redistribute a binary that
bundles `libheif`, you must comply with LGPL-3.0 for that shared library.

## Public Government Data Notice (OGL-NS)

This repository ships **software, schemas, and configuration examples only**. It
does not contain, and must not be committed with, government records.

A deployed instance that indexes Nova Scotia FOIPOP disclosure releases draws on
public records published by the Government of Nova Scotia. Those records remain
the property of their publishing bodies and are made available under the
**Open Government Licence – Nova Scotia (OGL-NS)**:

- Licence: https://novascotia.ca/opendata/licence.asp

Any public deployment that serves those records must:

1. attribute the source data under OGL-NS, including a link to the licence;
2. preserve each record's `official_source_url` and `official_pdf_url` so readers
   can reach the authoritative government copy; and
3. state that the government source is authoritative and that derived
   representations in the deployment are not official copies.

The MIT License in this repository applies to the software. It does not relicense
government records or third-party dependencies listed above.
