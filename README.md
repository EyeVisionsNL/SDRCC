# SDRCC documentation website

Published from the dedicated `gh-pages` branch, root folder. Application branches are independent.

Documentation baseline: stable SDRCC v0.81.29 and Android v2.0.8 (19 December 2026).

The published HTML currently contains eleven individually maintained pages, shared navigation, local screenshots and a full-text search index (`search.json`). The original Markdown snapshots are in `source/`; the newer Intelligence, Traffic Map and Remote Display guides are included there as well. Screenshots may depict earlier versions. Keep the published pages, search data and matching source snapshots synchronized when editing.

**Build note:** `build.py` is the historical eight-page builder. It predates the newer custom guide layout, screenshots and navigation; do not run it over the current site without first updating the builder to preserve all eleven pages. Edit the existing HTML and search index directly to retain the current published layout. GitHub Pages publishes the root without Jekyll.

The original GitHub Wiki remains separate. These guides are the documentation website linked from the main SDRCC README.
