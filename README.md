<p align="center">
  <img src="assets/icon.svg" width="96" height="96" alt="BloodNote icon">
</p>

<h1 align="center">BloodNote</h1>

<p align="center">
  <strong>A high-performance, local-first desktop notes app written entirely in <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br>
  Inspired by the calm clarity of Apple Notes — engineered to stay effortless at 10 MB, 150,000+ lines, and thousands of notes.
</p>

<p align="center">
  <img src="docs/screenshots/light.png" alt="BloodNote Light Theme" width="880">
</p>

---

## Why BloodNote?

Traditional desktop notes apps choke on massive documents: 20–30 second open times, typing and scroll lag on multi-thousand-line notes, sluggish search, UI freezes during indexing, and monolithic databases that risk data corruption.

BloodNote fixes these at the architecture level:

1. **B-tree UTF-8 Rope Buffer (never a flat string)** — `O(log n)` edits, `line_to_byte` / `byte_to_line`, slicing, and delta-based Undo/Redo with smart typing coalescing.
2. **Viewport-Only Virtualized Layout** — Word wrapping, CoreText glyph measurement, and incremental Markdown styling run **strictly on visible rows + overscan**, backed by a hybrid Sparse → Fenwick `LineHeightCache` and a 512-slot glyph cache (~95% of scroll frames perform zero layout work).
3. **Data Safety First (Plain `.md` + Atomic Saves)** — Every note is a plain UTF-8 Markdown file with YAML frontmatter in a folder you own. Saves use temp-file + `fsync` + atomic `rename` with crash recovery. Images/attachments live outside notes in content-addressed `assets/<sha256>.<ext>` and decode lazily on a background thread. SQLite/FTS5 (`pkg/bsqlite`) is strictly a disposable, 100% rebuildable index.
4. **Dual-Layer Power-User Search** — Cancellable asynchronous global search (`⇧⌘F` — exact, phrases, `AND`/`OR`/`NOT`, `tag:`, `folder:`, `title:`, `updated:`, `/regex/`, multi-line snippets, Title > Heading > Body ranking), instant fuzzy Quick Switcher (`⌘P`), and chunk-streaming in-note search (`⌘F`) that jumps straight to match `#4,000` without laying out intermediate lines.
5. **Built for Huge Notes** — Dynamic incremental Outline / Table of Contents (`#`..`######`), Section Folding (`⌘.`), draggable scrollbars with live `Line X / Y` scrubbing pill, instant Jump-to-Top / Jump-to-Bottom (`⌘↑` / `⌘↓` and floating `↑`/`↓` controls), drag-and-drop note organization, right-click context menus, customizable note sorting, and Light/Dark themes.

---

## Screenshots

| Dark Mode + Outline | 100,000-Line Stress Note (Match 4,000 of 5,000) |
|---|---|
| ![Dark Theme and Outline](docs/screenshots/dark-outline.png) | ![100k-line Stress Note](docs/screenshots/stress-100k.png) |

| Command Palette (`⌘K`) |
|---|
| ![Command Palette](docs/screenshots/command-palette.png) |

---

## Verified Performance Benchmarks (`-O3`)

Measured on Apple Silicon (`blood bench` / release test harness against synthetic 10 MB / 150,000-line notes and a 50 MB / 2,000-note corpus):

| Operation | Measured (`-O3`) | Budget |
|---|---:|---:|
| Open 10.3 MB / 150,000-line `.md` note (`load_note_rope` E2E) | **7.86 ms** (`1,308 MB/s`) | `< 10 ms` |
| Build Rope from 10.3 MB UTF-8 bytes (`Rope.from_bytes`) | **6.49 ms** (`1,584 MB/s`) | `< 10 ms` |
| Atomic save of 10.3 MB note (`save_note_rope`) | **2.57 ms** (`3,992 MB/s`) | Non-blocking |
| Keystroke in middle of 100,000-line note | **0.0055 ms** (`5.5 µs`) | `< 4 ms` |
| `LineHeightCache` init + newline/backspace on 150,000 lines | **0.00073 ms** (`730 ns`, 0 B init) | `O(1)` |
| First viewport frame on 150,000-line note | **0.173 ms** (zero off-screen layout) | `< 10 ms` |
| Jump directly to line 120,000 (150,000-line note) | **0.261 ms** | `< 10 ms` |
| Giant single line (200 KB with no `\n`) | **0.150 ms** | Zero freeze |
| Global search on 50 MB / 2,000 notes (FTS5 + snippets) | **8.37 ms** median | `< 25 ms` |
| In-note search on 100,000 lines + jump to match `#4,000` | **2.54 ms** (`3,026 MB/s`) | `< 10 ms` |
| Quick Switcher fuzzy search over 2,000 notes | **0.034 ms** (`34 µs`) | `< 2 ms` |
| UI `prepare_frame` during scroll (500,000-line note, real CoreText) | **20–31 µs** mean (`2.1 ms` worst) | `< 8.3 ms` (120 Hz) |

---

## Quick Start

### Prerequisites
- **[Blood](https://github.com/anomalyco/blood)** (`v0.0.21+`) installed in `~/.blood/bin/blood`
- macOS 13+ (Apple Silicon / Metal + CoreText)

### Build & Run
```bash
git clone https://github.com/metaforismo/bloodnote.git
cd bloodnote

# Type-check & run all tests (unit, property-based, formal model checking, UI)
blood check
blood test --release

# Build optimized release binary (-O3)
blood build --release

# Launch (defaults to ~/BloodNote)
./bloodnote
./bloodnote --dark
./bloodnote --vault ~/my-markdown-notes
```

### Install as a Native macOS App (`/Applications/BloodNote.app`)
```bash
./scripts/package_macos.sh
```
This compiles BloodNote with `-O3`, generates a multi-resolution `AppIcon.icns` from [`assets/icon.svg`](assets/icon.svg), creates and ad-hoc signs `/Applications/BloodNote.app`, and symlinks `~/.local/bin/bloodnote`.

---

## Companion Tools

### Import from Apple Notes (Read-Only & Idempotent)
Export your existing macOS Apple Notes into a BloodNote vault without modifying Apple Notes:
```bash
python3 scripts/import_apple_notes.py --vault ~/BloodNote
```
- Strictly read-only via macOS Automation (JXA); skips *Recently Deleted* and password-protected notes safely.
- Converts HTML bodies to clean Markdown, extracts inline base64 images into content-addressed `assets/<sha256>.<ext>` (converting HEIC/TIFF to PNG via `sips`), and writes atomically with deterministic IDs (`an-<hash>`) for idempotent re-runs.
- To also sync Apple Notes' `pinned` flags (stored in TCC-protected `NoteStore.sqlite`), grant Full Disk Access to your terminal once and run:
  ```bash
  python3 scripts/import_apple_notes.py --vault ~/BloodNote --sync-pinned
  ```

### Local Automatic Git Backup for Your Vault
Keep infinite local version history of your plain `.md` notes and `assets/` (ignoring the rebuildable `.bloodnote/index.sqlite` index):
```bash
# Initialize local Git repo inside ~/BloodNote and take an initial snapshot
./scripts/vault_git_backup.sh init --vault ~/BloodNote

# Optional: install a macOS LaunchAgent to auto-snapshot every 15 minutes (strictly local)
./scripts/vault_git_backup.sh install-launchd --vault ~/BloodNote

# Check status / remove LaunchAgent
./scripts/vault_git_backup.sh status --vault ~/BloodNote
./scripts/vault_git_backup.sh uninstall-launchd
```

---

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `⌘K` | Command Palette (includes **Generate 100k-line stress note**) |
| `⌘P` | Quick Switcher (fuzzy search by title) |
| `⇧⌘F` | Global Search (`tag:`, `folder:`, `title:`, `updated:>7d`, `"phrase"`, `/regex/`) |
| `⌘F` / `⌘G` / `⇧⌘G` | Find in note / Next match / Previous match |
| `⌘N` | New note |
| `⇧⌘P` | Pin / Unpin note |
| `⇧⌘M` / `⇧⌘T` | Move to folder / Edit tags |
| `⇧⌘A` / `⌘V` | Insert or paste image / attachment into `assets/` |
| `⌘.` | Fold / Unfold current heading section |
| `⌘1` / `⌘2` / `⌘3` | Toggle Sidebar / Note List / Outline |
| `⌘↑` / `⌘↓` | Jump to top / bottom of note |
| `⇧⌘L` | Toggle Light / Dark theme |
| `⌃⌘F` | Toggle Full Screen |

---

## Verification, Formal Methods & Benchmarks

BloodNote uses Blood's explicit effect system (`needs` / `provide`) so every I/O, clock, task, and SQLite layer is 100% deterministically testable via `std.sys.MemFs`, `std.sys.Clock.Test`, `std.tasks.Tasks.Deterministic`, and `sql.sqlite.Memory`:

- **Property-Based Testing with Shrinking (`pkg/verify`)**: Tests the UTF-8 B-tree Rope against a flat-string oracle across random insert/delete/split/undo/redo sequences (including multi-byte UTF-8 and emoji), plus bidirectional `visible <-> logical` folding bijections.
- **Exhaustive Finite-State Model Checking (`pkg/verify`)**:
  - Atomic autosave & crash recovery state machine (**77 states, 106 edges, depth 21**, proving zero data loss, monotonicity, liveness, and mutation gates catching `InPlaceTruncate` / `SkipTmpSync`).
  - Asynchronous search query cancellation lifecycle (proving superseded generation results are never accepted + mutation gate).

Run individual benchmark suites:
```bash
blood bench src/rope/rope_bench.blood --samples 15
blood bench src/storage/storage_bench.blood --samples 15
blood bench src/layout/layout_bench.blood --samples 15
blood bench src/search/search_bench.blood --samples 15
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full module map, effect boundaries, and design notes.

---

## License

MIT — see [`LICENSE`](LICENSE).
