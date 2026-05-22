# CodeVis — Session Status

## Bug Fix: Import Resolution — 0 edges → 50 edges

### Problem
The Code Map was loading file nodes correctly but showing **0 edges** (no relationships between files).

### Root Cause
Two bugs in `parser/analyzer.py` — `_resolve_import` function:

**Bug 1 — `lstrip(".")` corrupted relative paths**
`"./auth.js".lstrip(".")` produces `"/auth.js"`. Python's `pathlib` treats a leading `/` as an absolute path, so `base / "/auth.js"` silently discarded `base` and produced a path that was never in `path_to_id`. Every relative import resolved to nothing.

**Bug 2 — TypeScript `.js` import aliases not handled**
TypeScript codebases write `import './auth.js'` at source time, but the actual file on disk is `auth.ts`. The resolver was looking up `auth.js` in `path_to_id`, which only contains `.ts` entries, so all TS-to-TS imports failed to resolve.

### Fix Applied
Rewrote `_resolve_import` to:
- Walk import path segments manually (`split("/")`, handle `.` and `..`) instead of using `lstrip(".")`
- Strip any known source extension (`.js`, `.ts`, `.tsx`, etc.) from the import path before probing, then try all source alternatives in order: `.ts → .tsx → .js → .jsx → .py`
- Added directory index resolution (`./tools` → `tools/index.ts`)

### Files Changed
| File | Notes |
|------|-------|
| `parser/analyzer.py` | Source — fixed `_resolve_import` |
| `~/.vscode/extensions/codevis.codevis-0.1.0/parser/analyzer.py` | Installed extension — same fix applied live (no rebuild required) |

### Result
| Metric | Before | After |
|--------|--------|-------|
| Files detected | 18 | 18 |
| Edges detected | 0 | 50 |

Clicking a node now highlights its connected neighbours and draws relationship lines as intended.
