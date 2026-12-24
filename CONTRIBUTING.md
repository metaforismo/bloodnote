# Contributing to BloodNote

Thank you for your interest in contributing to BloodNote!

## Development Setup

1. Install the [Blood](https://github.com/anomalyco/blood) toolchain (`v0.0.21+`) so `blood` is on your `PATH`.
2. Clone the repository and verify the build:
   ```bash
   blood check
   blood test --release
   ```

## Architectural Rules

- **Explicit effects (`needs` / `provide`):** Never call `provide { ... }` in library modules. Only `src/main.blood` and `*_tests.blood` may provide capabilities.
- **No flat-string document operations:** All document mutations, lookups, and searches must operate on `bloodnote.rope.Rope` in `O(log n)` or chunk-streaming `O(n)`.
- **Viewport-only layout:** Never lay out, wrap, or measure off-screen lines. Any new editor feature must preserve `O(viewport)` work per frame.
- **Plain Markdown source of truth:** Never store authoritative user data only in SQLite. `.bloodnote/index.sqlite` must always remain 100% rebuildable from `notes/*.md`.
- **Deterministic tests:** All storage, indexing, search, and concurrency tests must run deterministically using `MemFs`, `Clock.Test`, `sql.sqlite.Memory`, and `Tasks.Deterministic`.

## Verification Checklist Before Opening a PR

```bash
blood check
blood test --release
blood bench src/rope/rope_bench.blood --samples 15
blood bench src/layout/layout_bench.blood --samples 15
```

If you change UI rendering, you can capture offscreen Retina screenshots without opening a window:
```bash
blood build --release
./bloodnote --vault /tmp/bn-demo --light --screenshot /tmp/bn-light.png
./bloodnote --vault /tmp/bn-demo --dark --scene outline --screenshot /tmp/bn-dark.png
./bloodnote --vault /tmp/bn-demo --light --scene stress --screenshot /tmp/bn-stress.png
```
