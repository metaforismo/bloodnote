# BloodNote — Technical Architecture

BloodNote is a local-first desktop notes application written entirely in **Blood** (`anomalyco/blood` `v0.0.21`), designed to handle massive Markdown documents (10 MB / 150,000+ lines) and multi-thousand-note vaults without UI stalls or frame drops.

---

## 1. Platform & Blood Toolchain Overview

### Verified Blood APIs (`v0.0.21`)
- **Explicit Effect System (`needs` / `provide`):** All external effects (`std.sys.Fs`, `std.sys.Clock`, `std.sys.Stdio`, `std.sys.Env`, `std.tasks.Tasks`, `sql.Db`, `ui.WindowHost`, `ui.desktop.Host`) are declared explicitly. Only `src/main.blood` and `*_tests.blood` call `provide { ... }`.
- **Deterministic Test Harnesses:** `std.sys.MemFs`, `std.sys.Clock.Test`, `std.tasks.Tasks.Deterministic`, and `sql.sqlite.Memory`.
- **Structured Concurrency:** `std.tasks.{scope, fork, CancelSource, CancelToken}`, `std.sync.{Channel, Mutex, Atomic, Shared}`.
- **Durable Storage:** `std.sys.Fs.write_durable(path, bytes, SyncMode.Stable)` (temp file in same directory + `write_all` + `fsync` + atomic `rename` + directory sync).
- **First-Party Packages (`package.blood`):**
  - `bsqlite`, `sql`, `sql.sqlite`: Pure-Blood SQLite 3 + FTS5 v4 engine (used strictly as a disposable, rebuildable index).
  - `verify`: Property-based testing with shrinking + exhaustive BFS state-space model checking with liveness & mutation gates.
  - `fuzzy`: Zero-allocation Smith-Waterman fuzzy matcher.
  - `regex`: Pure-Blood regex engine.
  - `cache`: Bounded LRU cache.
  - `image`: Pure-Blood PNG/JPEG/GIF/WebP/BMP/QOI/PPM decoder & resizer.
  - `ui`, `ui.desktop`, `ui.tokens`: Native GPU rendering (Metal + CoreText on macOS), file pickers, and PNG/file clipboard.

### `pkg/ui` Gaps & Minimal Clean Implementations
1. **Multi-line interactive editor:** `pkg/ui`'s built-in text inputs are single-line. BloodNote implements a custom virtualized editor directly on top of its UTF-8 Rope using raw `v.on_input` events, CoreText `WindowHost.field_offsets` hit-testing, direct `paint_rect` / `paint_text` painting, and `set_ime_cursor`.
2. **Custom window loop & background worker wakeup:** BloodNote uses an explicit `Window.open` + `Scene.new` + `poll_inputs_with` / `step_host_with` / `present` loop with `SurfaceMode.Standard { unified_toolbar: false, tabbed: true }`. Background worker results wake the sleeping window via `blood_ui_post_event` (`shareable extern service HostPost`) — zero polling.
3. **Proportional virtualized word-wrap:** Implemented via a hybrid Sparse → Fenwick `LineHeightCache` (`O(1)` 0-byte initialization on 150k+ lines), real CoreText glyph measurement cached in a 512-slot per-note cache, and a zero-work scroll fast-path (~95% of consecutive scroll frames perform zero layout or measurement work).
4. **External image/attachment insertion:** Supports `⌘V` (pasting PNGs or files from clipboard via `ui.desktop.Host.clipboard_read_png` / `clipboard_read_files`) and `⇧⌘A` (native file picker via `ui.desktop.open_files`), hashing into `assets/<sha256>.<ext>` and decoding lazily off-thread when visible.

---

## 2. Five Architectural Pillars

### Pillar 1 — B-tree UTF-8 Rope + Delta Undo/Redo (`src/rope/`)
- Leaf chunks of 1–4 KB valid UTF-8 with SWAR 8-byte newline/character scanning.
- Every internal node aggregates `byte_len`, `line_count`, and `char_count`, enabling `O(log n)` insert, delete, replace, slice, `line_to_byte`, and `byte_to_line`.
- `EditHistory` stores compact delta operations (never full document snapshots) with time- and adjacency-based keystroke coalescing.

### Pillar 2 — Viewport-Only Virtualized Layout (`src/layout/`, `src/ui/frame.blood`)
- **Hard invariant:** Never lay out, wrap, or style off-screen lines.
- `LineHeightCache` starts in Sparse mode (0 bytes allocated on open) and automatically promotes to a Fenwick tree only if measured entries exceed the sparse threshold, supporting `O(log n)` prefix-sum `y_offset_for_row` and `row_at_y`, plus `apply_line_delta` on Enter/Backspace.
- Giant single lines (`> MAX_STYLED_LINE_BYTES`) are safely capped on UTF-8 boundaries and styled linearly to prevent pathological backtracking.
- `style_single_viewport_row` lets the GPU frontend style only newly entering rows during incremental sliding-window scrolling without mutating `LineHeightCache` twice.

### Pillar 3 — Data Safety First Storage (`src/storage/`)
- **Source of truth:** Plain UTF-8 Markdown files in `<vault>/notes/<id>.md` with YAML frontmatter (`id`, `title`, `folder`, `tags`, `created_at`, `updated_at`, `pinned`).
- **Zero-copy fast open (`load_note_rope`):** Parses frontmatter directly from leading bytes and loads the body directly into `Rope.from_bytes` (7.86 ms for 10.3 MB).
- **Atomic writes & recovery (`atomic.blood`):** Writes to a temporary file in the same directory, calls `fsync`, rotates `.bak`, and performs atomic `rename`. Startup `recover_vault_dir` cleans up interrupted writes.
- **Content-addressed assets (`assets.blood`):** Externalized into `<vault>/assets/<sha256>.<ext>` with bounded RGBA8 LRU cache (`ImageCache`).
- **Disposable SQLite/FTS5 index (`index.blood`, `vault.blood`):** Stored at `<vault>/.bloodnote/index.sqlite`. If missing or corrupt, `main.blood` deletes and rebuilds it 100% from the `.md` files automatically.

### Pillar 4 — Dual-Layer Search Engine (`src/search/`)
- **Query parser (`query.blood`):** Exact phrases, `AND` / `OR` / `NOT` (`-term`), `tag:`, `folder:`, `title:`, `updated:>7d`, and `/regex/i`.
- **Global search (`global.blood`):** Runs asynchronously on the worker thread with `CancelSource`/`CancelToken` cancellation on every keystroke; combines SQLite FTS5 candidate retrieval with SIMD fast-paths, multi-line context snippets, and Title > Heading > Body ranking.
- **In-note search (`in_note.blood`):** Streams directly over Rope leaf chunks (handles cross-chunk matches cleanly with exact `(line, col)` tracking) and jumps straight to any match (e.g., `#4,000`) without laying out intermediate lines.

### Pillar 5 — Navigation & Desktop UX (`src/outline/`, `src/ui/`)
- **Incremental Outline (`outline.blood`):** Tracks ATX headings `#`..`######` and code-fence intervals (`in_code_fence_before_line` in `O(log f)` so syntax highlighting is accurate even after jumping directly to line 120,000).
- **Section Folding:** Maintains sorted folded ranges with `O(log k)` bidirectional `visible <-> logical` line mapping.
- **Pure Elm-style UI (`src/ui/state.blood`):** `reduce_msg` and `reduce_event` are pure state transitions returning `WorkerCmd`s, making all keyboard/pointer/drag/sort/context-menu behavior 100% unit-testable without a window.

---

## 3. Module Map

```text
package.blood                    # Package manifest & pinned first-party Blood deps
assets/
├── icon.svg                     # Vector app icon (macOS squircle + crimson nib)
└── mark.svg                     # Monochrome/in-app brand mark
scripts/
├── package_macos.sh             # Release build + AppIcon.icns + /Applications/BloodNote.app
├── import_apple_notes.py        # Read-only Apple Notes -> BloodNote Markdown importer
└── vault_git_backup.sh          # Local Git vault snapshot & macOS LaunchAgent installer
src/
├── main.blood                   # CLI entry point (ONLY production `provide { ... }`)
├── types.blood                  # Core domain types, refinement types & contracts
├── effects.blood                # Capability boundaries (`needs`)
├── rope/                        # UTF-8 B-tree Rope, delta EditHistory, PBT & 10 MB bench
├── storage/                     # Frontmatter, atomic I/O, assets LRU, SQLite/FTS5, verify
├── search/                      # Query parser, global FTS5/fuzzy/regex, in-note & 50 MB bench
├── outline/                     # Dynamic ATX Outline, code-fence map & Section Folding
├── layout/                      # Sparse->Fenwick LineHeightCache & viewport-only styler
└── ui/                          # Design system, Elm reducer, CoreText frame, GPU views, worker
```

---

## 4. Effect Boundaries

| Layer | Effects (`needs`) | Deterministic Test Layer |
|---|---|---|
| Core pure (`types`, `rope`, `outline`, `layout`, `search.query`, `search.in_note`, `storage.frontmatter`) | None (`needs {}`) | Direct + `verify.property` |
| File storage & assets (`storage.atomic`, `storage.assets`, `storage.vault`) | `std.sys.Fs`, `std.sys.Clock` | `std.sys.MemFs`, `std.sys.Clock.Test` |
| Search index (`storage.index`) | `sql.Db` | `sql.sqlite.Memory` |
| Global search (`search.global`) | `std.tasks.Tasks`, `sql.Db`, `std.sys.Fs` | `Tasks.Deterministic`, `sql.sqlite.Memory`, `MemFs` |
| UI reducer (`ui.state`) | None (`needs {}`) | Direct pure tests |
| UI frame (`ui.frame`) | `ui.TextMeasure` | `ui.GridMeasure` (tests) / `ui.HostMeasure` (CoreText) |
| App host (`ui.app`, `ui.worker`) | `ui.WindowHost`, `ui.desktop.Host`, `HostPost`, `Tasks`, `Db`, `Fs`, `Clock`, `Stdio` | Provided only in `src/main.blood` |
