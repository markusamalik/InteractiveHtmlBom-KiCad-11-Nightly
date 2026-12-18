# KiCad 11 Nightly compatibility patch

## Why this fork exists

KiCad 11 removes the legacy embedded SWIG `pcbnew` interface used by older
versions of InteractiveHtmlBom. The replacement is KiCad's IPC API, where the
plugin runs as a separate Python process and communicates with the open PCB
Editor.

The IPC backend in this fork is based on upstream pull request
[openscopeproject/InteractiveHtmlBom#555](https://github.com/openscopeproject/InteractiveHtmlBom/pull/555).

## Additional fixes in this fork

- Adds the KiCad IPC plugin manifest and separate-process entry point.
- Keeps InteractiveHtmlBom 2.12.0 behavior and the legacy parser intact.
- Avoids loading the obsolete `pcbnew` module inside the IPC process on
  Windows.
- Preserves polygon hole contours for even-odd rendering.
- Handles `ReferencePoint` and `Body3D` footprint items from KiCad 10.99 builds.
- Uses the project's saved iBOM settings when wxPython is unavailable.
- Writes startup failures to
  `%LOCALAPPDATA%/KiCad/10.99/interactive-html-bom.log` and displays a visible
  error instead of closing silently.

### Footprint compatibility

The pinned `kicad-python` binding cannot deserialize some new footprint
items. The compatibility layer skips unsupported reference points and 3D
bodies because neither contributes to the 2D iBOM rendering. Unexpected item
types still raise an error.

### Windows IPC conflicts

The toolbar action first uses the launching instance's IPC endpoint and token.
If the endpoint is shared or unreachable, iBOM tries the instance-specific
endpoint with the same token. On affected builds, iBOM can use a separate
`kicad-cli api-server` process to read the saved board. It checks the board
path against the launching process arguments and its PCB editor title. If the
board is marked as modified or cannot be identified, iBOM shows instructions
instead of exporting another file. This fallback requires the KiCad 11
headless API and uses the board as last saved to disk.

## Verification performed

- Plugin manifest validated against the schema shipped with KiCad 10.99.
- Python sources compiled and imported successfully.
- IPC connection tested with a real KiCad API server.
- The compatibility layer retained pads while skipping unsupported
  `ReferencePoint` and `Body3D` items.
- In the Windows fallback, the toolbar action generated an HTML BOM for a
  saved board with 133 footprints. The board-selection check rejected an
  unsaved board and a mismatched editor title.
- The resulting `ibom.html` contained PCB data and opened successfully in a
  browser.

## Known limitations

The current stable IPC bindings do not expose every data item available through
the old SWIG API. Custom local board-outline clipping, barcodes, some dimensions,
and some advanced variant data may therefore differ in IPC mode. Normal
footprints, pads, tracks, vias, zones, nets, BOM fields, DNP fields, and the
interactive HTML interface are supported.

## Troubleshooting

If the toolbar action is missing:

1. Confirm that `plugin.json` is directly inside the extracted plugin folder.
2. Enable the KiCad API server under **Preferences → Plugins**.
3. Confirm that a Python interpreter with wxPython is configured there.
4. Restart the complete PCB Editor.

If the plugin window closes or generation fails, inspect:

```text
%LOCALAPPDATA%/KiCad/10.99/interactive-html-bom.log
```

Please include that log, the exact KiCad nightly version, and a minimal test
board when reporting an issue. Do not upload proprietary board files unless
you have permission to share them.
