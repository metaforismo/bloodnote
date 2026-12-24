#!/usr/bin/env python3
"""
Apple Notes -> BloodNote Importer (Read-Only, Atomic, Idempotent)

Exports notes from macOS Apple Notes via the official macOS Automation API (JXA)
into a BloodNote vault as plain UTF-8 Markdown files with YAML frontmatter and
content-addressed SHA-256 attachments in `assets/`.

Best practices enforced:
- Strictly read-only on Apple Notes (never modifies or deletes source notes).
- Skips Recently Deleted and password-protected (locked) notes safely.
- Streams notes via a temporary JSONL file (no stdout/IPC truncation on huge notes).
- Decodes embedded base64 images into `assets/<sha256>.<ext>` (converting HEIC/TIFF
  to PNG via macOS `sips` so BloodNote decodes them natively) and deduplicates by hash.
- Deterministic note IDs (`an-<sha256[:12]>`) for safe, idempotent re-runs.
- Atomic writes (temp file + fsync + os.replace) matching BloodNote's safety contract.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


DELETED_FOLDER_NAMES = {
    "recently deleted",
    "eliminati di recente",
    "zuletzt gelöscht",
    "suppressions récentes",
    "eliminado recientemente",
    "apagadas recentemente",
}

MIME_TO_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
    "image/heic": "heic",
    "image/heif": "heic",
    "image/svg+xml": "svg",
}

CONVERT_TO_PNG_EXTS = {"heic", "heif", "tiff", "tif"}

DATA_IMG_RE = re.compile(
    r"^data:(image/[a-zA-Z0-9.+-]+)(?:;[^,]*)?;base64,(.*)$",
    re.IGNORECASE | re.DOTALL,
)

TAG_RE = re.compile(r"(?<![A-Za-z0-9_/:.#])#([A-Za-z][A-Za-z0-9_-]{1,31})\b")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes atomically using temp file + fsync + os.replace in the same dir."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def convert_to_png_macos(raw: bytes, ext: str) -> bytes | None:
    """Convert HEIC/TIFF to PNG via macOS sips so BloodNote can render it natively."""
    tmp_dir = tempfile.mkdtemp(prefix="bn_img_")
    try:
        src = Path(tmp_dir) / f"in.{ext}"
        dst = Path(tmp_dir) / "out.png"
        src.write_bytes(raw)
        res = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "png", str(src), "--out", str(dst)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode == 0 and dst.exists():
            return dst.read_bytes()
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class AssetStore:
    """Content-addressed SHA-256 asset store matching BloodNote's `assets/` layout."""

    def __init__(self, vault_dir: Path, dry_run: bool = False) -> None:
        self.assets_dir = vault_dir / "assets"
        self.dry_run = dry_run
        self.written_count = 0
        self.dedup_count = 0
        self.total_bytes = 0
        self._seen: set[str] = set()
        if not dry_run:
            self.assets_dir.mkdir(parents=True, exist_ok=True)

    def store_bytes(self, raw: bytes, ext: str) -> str:
        ext = ext.lower().lstrip(".")
        if ext in CONVERT_TO_PNG_EXTS:
            converted = convert_to_png_macos(raw, ext)
            if converted is not None:
                raw = converted
                ext = "png"
        if not ext or not re.fullmatch(r"[a-z0-9]{1,8}", ext):
            ext = "bin"
        digest = hashlib.sha256(raw).hexdigest()
        rel_path = f"assets/{digest}.{ext}"
        dest = self.assets_dir / f"{digest}.{ext}"
        if digest in self._seen or dest.exists():
            self.dedup_count += 1
        else:
            self.written_count += 1
            self.total_bytes += len(raw)
            if not self.dry_run:
                atomic_write_bytes(dest, raw)
        self._seen.add(digest)
        return rel_path


class AppleNotesHTMLToMarkdown(HTMLParser):
    """Converts Apple Notes HTML body into clean Markdown with external SHA-256 assets."""

    def __init__(self, assets: AssetStore) -> None:
        super().__init__(convert_charrefs=False)
        self.assets = assets
        self.out: list[str] = []
        self.list_stack: list[tuple[str, int]] = []  # ('ul'|'ol', counter)
        self.in_pre = False
        self.in_tt = False
        self.link_stack: list[tuple[str, list[str]]] = []
        self.table_rows: list[list[str]] = []
        self.in_table = False
        self.in_cell = False
        self.cell_buf: list[str] = []
        self.heading_level = 0
        self.in_blockquote = False
        self.images_extracted = 0

    def _emit(self, text: str) -> None:
        if self.in_cell:
            self.cell_buf.append(text)
        elif self.link_stack:
            self.link_stack[-1][1].append(text)
        else:
            self.out.append(text)

    def _ensure_newline(self, count: int = 1) -> None:
        if self.in_cell:
            if self.cell_buf and not self.cell_buf[-1].endswith(" "):
                self.cell_buf.append(" ")
            return
        buf = self.link_stack[-1][1] if self.link_stack else self.out
        tail = "".join(buf[-4:]) if buf else ""
        if not tail:
            return
        existing = len(tail) - len(tail.rstrip("\n"))
        if existing < count:
            buf.append("\n" * (count - existing))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._ensure_newline(2)
            lvl = int(tag[1])
            self.heading_level = lvl
            self._emit("#" * lvl + " ")
        elif tag == "br":
            if self.in_cell:
                self._emit(" ")
            else:
                self._emit("\n")
        elif tag in ("div", "p"):
            if not self.in_cell:
                self._ensure_newline(1)
                if self.in_blockquote:
                    self._emit("> ")
        elif tag == "hr":
            self._ensure_newline(2)
            self._emit("---\n\n")
        elif tag == "blockquote":
            self._ensure_newline(2)
            self.in_blockquote = True
            self._emit("> ")
        elif tag in ("b", "strong"):
            self._emit("**")
        elif tag in ("i", "em"):
            self._emit("*")
        elif tag in ("s", "strike", "del"):
            self._emit("~~")
        elif tag in ("tt", "code"):
            if not self.in_pre:
                self.in_tt = True
                self._emit("`")
        elif tag == "pre":
            self._ensure_newline(2)
            self.in_pre = True
            self._emit("```\n")
        elif tag == "ul":
            if not self.list_stack:
                self._ensure_newline(1)
            self.list_stack.append(("ul", 0))
        elif tag == "ol":
            if not self.list_stack:
                self._ensure_newline(1)
            self.list_stack.append(("ol", 0))
        elif tag == "li":
            self._ensure_newline(1)
            indent = "  " * max(0, len(self.list_stack) - 1)
            if self.list_stack:
                kind, idx = self.list_stack[-1]
                idx += 1
                self.list_stack[-1] = (kind, idx)
                marker = f"{idx}. " if kind == "ol" else "- "
            else:
                marker = "- "
            self._emit(indent + marker)
        elif tag == "a":
            href = attr_map.get("href", "").strip()
            self.link_stack.append((href, []))
        elif tag == "img":
            src = attr_map.get("src", "").strip()
            alt = attr_map.get("alt", "").strip().replace("\n", " ").replace("]", "")
            m = DATA_IMG_RE.match(src)
            if m:
                mime = m.group(1).lower()
                b64 = re.sub(r"\s+", "", m.group(2))
                try:
                    raw = base64.b64decode(b64, validate=False)
                    if raw:
                        ext = MIME_TO_EXT.get(mime, "png")
                        rel = self.assets.store_bytes(raw, ext)
                        self.images_extracted += 1
                        self._ensure_newline(1)
                        self._emit(f"![{alt or 'image'}]({rel})")
                        self._ensure_newline(1)
                except Exception:
                    pass
            elif src.startswith(("http://", "https://")):
                self._emit(f"![{alt or 'image'}]({src})")
        elif tag == "table":
            self._ensure_newline(2)
            self.in_table = True
            self.table_rows = []
        elif tag == "tr" and self.in_table:
            self.table_rows.append([])
        elif tag in ("td", "th") and self.in_table:
            self.in_cell = True
            self.cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.heading_level = 0
            self._ensure_newline(2)
        elif tag in ("div", "p"):
            if not self.in_cell:
                self._ensure_newline(1)
        elif tag == "blockquote":
            self.in_blockquote = False
            self._ensure_newline(2)
        elif tag in ("b", "strong"):
            self._emit("**")
        elif tag in ("i", "em"):
            self._emit("*")
        elif tag in ("s", "strike", "del"):
            self._emit("~~")
        elif tag in ("tt", "code"):
            if not self.in_pre and self.in_tt:
                self.in_tt = False
                self._emit("`")
        elif tag == "pre":
            self.in_pre = False
            self._ensure_newline(1)
            self._emit("```\n\n")
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
            if not self.list_stack:
                self._ensure_newline(1)
        elif tag == "li":
            self._ensure_newline(1)
        elif tag == "a":
            if self.link_stack:
                href, text_parts = self.link_stack.pop()
                label = "".join(text_parts).strip()
                if href and label and label != href:
                    self._emit(f"[{label}]({href})")
                elif href:
                    self._emit(href)
                elif label:
                    self._emit(label)
        elif tag in ("td", "th") and self.in_table:
            cell_text = re.sub(r"\s+", " ", "".join(self.cell_buf)).strip()
            cell_text = cell_text.replace("|", "\\|")
            if not self.table_rows:
                self.table_rows.append([])
            self.table_rows[-1].append(cell_text)
            self.in_cell = False
            self.cell_buf = []
        elif tag == "table" and self.in_table:
            self.in_table = False
            self._flush_table()

    def _flush_table(self) -> None:
        rows = [r for r in self.table_rows if any(c for c in r)]
        self.table_rows = []
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        lines: list[str] = []
        for idx, r in enumerate(rows):
            padded = r + [""] * (ncols - len(r))
            lines.append("| " + " | ".join(padded) + " |")
            if idx == 0:
                lines.append("| " + " | ".join(["---"] * ncols) + " |")
        self._ensure_newline(2)
        self._emit("\n".join(lines) + "\n\n")

    def handle_data(self, data: str) -> None:
        if not data:
            return
        text = data.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
        if not self.in_pre:
            # Collapse pure indentation whitespace injected by Apple Notes HTML formatting
            if text.strip() == "" and "\n" in text:
                return
        self._emit(text)

    def handle_entityref(self, name: str) -> None:
        ch = html.unescape(f"&{name};").replace("\xa0", " ")
        self._emit(ch)

    def handle_charref(self, name: str) -> None:
        ch = html.unescape(f"&#{name};").replace("\xa0", " ")
        self._emit(ch)

    def get_markdown(self) -> str:
        raw = "".join(self.out)
        # Clean empty emphasis markers like **** or ** **
        raw = re.sub(r"\*\*\s*\*\*", "", raw)
        raw = re.sub(r"(?<!\*)\*\s*\*(?!\*)", "", raw)
        raw = re.sub(r"``", "", raw)
        # Trim trailing spaces on each line (except markdown linebreaks)
        lines = [line.rstrip(" \t") for line in raw.split("\n")]
        # Collapse runs of >= 3 blank lines into 2 newlines (1 blank line)
        cleaned: list[str] = []
        blank_run = 0
        for line in lines:
            if line == "":
                blank_run += 1
                if blank_run <= 1:
                    cleaned.append("")
            else:
                blank_run = 0
                cleaned.append(line)
        result = "\n".join(cleaned).strip("\n") + "\n"
        return result


def yaml_escape(s: str) -> str:
    """Matches BloodNote's `fm_escape_value` rules in src/storage/frontmatter.blood."""
    s = s.replace("\r", " ").replace("\n", " ").strip()
    if not s:
        return ""
    needs_quote = (
        s[0] in (" ", "\t", "[", "#", "'", '"')
        or s[-1] in (" ", "\t")
        or any(ch in s for ch in (":", '"', "\\", "\t"))
    )
    if not needs_quote:
        return s
    escaped = s.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t")
    return f'"{escaped}"'


def extract_tags(markdown: str) -> list[str]:
    """Extract clean #tags from Markdown outside fenced code blocks."""
    tags: list[str] = []
    seen: set[str] = set()
    in_fence = False
    for line in markdown.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or stripped.startswith("#"):
            continue
        for m in TAG_RE.finditer(line):
            t = m.group(1).lower()
            if t not in seen and len(tags) < 12:
                seen.add(t)
                tags.append(t)
    return tags


def format_frontmatter(
    note_id: str,
    title: str,
    folder: str,
    tags: list[str],
    created_at: int,
    updated_at: int,
    pinned: bool = False,
) -> str:
    tags_str = "[" + ", ".join(yaml_escape(t) for t in tags) + "]"
    lines = [
        "---",
        f"id: {yaml_escape(note_id)}",
        f"title: {yaml_escape(title)}",
        f"folder: {yaml_escape(folder)}",
        f"tags: {tags_str}",
        f"created_at: {created_at}",
        f"updated_at: {updated_at}",
        f"pinned: {'true' if pinned else 'false'}",
        "---",
        "",
    ]
    return "\n".join(lines)


JXA_EXPORT_SCRIPT = r"""
ObjC.import('Foundation');

function run(argv) {
  const outPath = argv[0];
  const includeDeleted = argv[1] === '1';
  const fm = $.NSFileManager.defaultManager;
  fm.createFileAtPathContentsAttributes(outPath, $.NSData.data, $());
  const fh = $.NSFileHandle.fileHandleForWritingAtPath(outPath);

  const deletedNames = new Set([
    'recently deleted', 'eliminati di recente', 'zuletzt gelöscht',
    'suppressions récentes', 'eliminado recientemente', 'apagadas recentemente'
  ]);

  function writeLine(obj) {
    const line = JSON.stringify(obj) + '\n';
    const data = $(line).dataUsingEncoding($.NSUTF8StringEncoding);
    fh.writeData(data);
  }

  const Notes = Application('Notes');
  const accounts = Notes.accounts();
  const stats = {
    folders: 0,
    exported: 0,
    skippedDeleted: 0,
    skippedLocked: 0,
    errors: 0
  };

  for (let ai = 0; ai < accounts.length; ai++) {
    const acc = accounts[ai];
    const accName = String(acc.name() || 'iCloud');
    const folders = acc.folders();
    for (let fi = 0; fi < folders.length; fi++) {
      const folder = folders[fi];
      const rawFolderName = String(folder.name() || 'Notes');
      const folderName = rawFolderName.trim() || 'Notes';
      const isDeleted = deletedNames.has(folderName.toLowerCase());
      const notes = folder.notes();
      const count = notes.length;
      if (isDeleted && !includeDeleted) {
        stats.skippedDeleted += count;
        continue;
      }
      stats.folders += 1;
      if (count === 0) continue;

      let ids, names, lockedArr, createdArr, updatedArr;
      try {
        ids = folder.notes.id();
        names = folder.notes.name();
        lockedArr = folder.notes.passwordProtected();
        createdArr = folder.notes.creationDate();
        updatedArr = folder.notes.modificationDate();
      } catch (e) {
        ids = null;
      }

      let bodies = null;
      if (ids && lockedArr && !lockedArr.some(Boolean) && count <= 50) {
        try { bodies = folder.notes.body(); } catch (e) { bodies = null; }
      }

      for (let ni = 0; ni < count; ni++) {
        try {
          const isLocked = lockedArr ? Boolean(lockedArr[ni]) : Boolean(notes[ni].passwordProtected());
          if (isLocked) {
            stats.skippedLocked += 1;
            continue;
          }
          const bodyStr = bodies ? String(bodies[ni] || '') : String(notes[ni].body() || '');
          const rec = {
            id: String(ids ? ids[ni] : (notes[ni].id() || '')),
            title: String(names ? names[ni] : (notes[ni].name() || '')),
            folder: folderName,
            account: accName,
            created_at: Math.round((createdArr ? createdArr[ni] : notes[ni].creationDate()).getTime()),
            updated_at: Math.round((updatedArr ? updatedArr[ni] : notes[ni].modificationDate()).getTime()),
            body: bodyStr
          };
          writeLine(rec);
          stats.exported += 1;
        } catch (e) {
          stats.errors += 1;
        }
      }
    }
  }
  if (typeof fh.synchronizeFile === 'function') { try { fh.synchronizeFile(); } catch (e) {} }
  if (typeof fh.closeAndReturnError === 'function') { try { fh.closeAndReturnError($()); } catch (e) {} }
  else if (typeof fh.closeFile === 'function') { try { fh.closeFile(); } catch (e) {} }
  return JSON.stringify(stats);
}
"""


def read_apple_notes_pinned_ids() -> tuple[set[str] | None, str]:
    """
    Attempts a strictly read-only snapshot read of Apple Notes' local NoteStore.sqlite
    to recover `ZISPINNED = 1` note IDs (which macOS AppleScript/JXA does not expose).
    Returns `(set_of_bloodnote_ids, status_message)`. Never bypasses macOS TCC.
    """
    src_dir = Path.home() / "Library" / "Group Containers" / "group.com.apple.notes"
    src_db = src_dir / "NoteStore.sqlite"
    if not src_db.exists():
        return None, "NoteStore.sqlite not found"

    tmp_dir = Path(tempfile.mkdtemp(prefix="bn_pin_sync_"))
    try:
        for fn in ("NoteStore.sqlite", "NoteStore.sqlite-wal", "NoteStore.sqlite-shm"):
            p = src_dir / fn
            if p.exists():
                shutil.copy2(p, tmp_dir / fn)
        con = sqlite3.connect(f"file:{tmp_dir / 'NoteStore.sqlite'}?mode=ro", uri=True)
        try:
            cur = con.cursor()
            store_uuid_row = cur.execute("SELECT Z_UUID FROM Z_METADATA LIMIT 1").fetchone()
            store_uuid = str(store_uuid_row[0]) if store_uuid_row and store_uuid_row[0] else ""
            ent_row = cur.execute(
                "SELECT Z_ENT FROM Z_PRIMARYKEY WHERE Z_NAME = 'ICNote' LIMIT 1"
            ).fetchone()
            if not ent_row or not store_uuid:
                return set(), "schema mismatch"
            note_ent = int(ent_row[0])
            rows = cur.execute(
                """
                SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT
                WHERE Z_ENT = ? AND COALESCE(ZISPINNED, 0) = 1 AND COALESCE(ZMARKEDFORDELETION, 0) = 0
                """,
                (note_ent,),
            ).fetchall()
            pinned_bn_ids: set[str] = set()
            for (pk,) in rows:
                core_id = f"x-coredata://{store_uuid}/ICNote/p{pk}"
                digest = hashlib.sha256(core_id.encode("utf-8")).hexdigest()[:12]
                pinned_bn_ids.add(f"an-{digest}")
            return pinned_bn_ids, "ok"
        finally:
            con.close()
    except PermissionError:
        return (
            None,
            "Full Disk Access required to read NoteStore.sqlite (macOS TCC). "
            "Grant Full Disk Access to Terminal in System Settings -> Privacy & Security -> Full Disk Access, "
            "then run: python3 scripts/import_apple_notes.py --sync-pinned",
        )
    except Exception as e:
        return None, f"sqlite error: {e}"
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def sync_pinned_only(vault_dir: Path, dry_run: bool) -> int:
    pinned_ids, status = read_apple_notes_pinned_ids()
    if pinned_ids is None:
        print(json.dumps({"ok": False, "reason": status}, indent=2, ensure_ascii=False))
        return 1
    notes_dir = vault_dir / "notes"
    updated = 0
    matched = 0
    for p in sorted(notes_dir.glob("an-*.md")):
        raw = p.read_text(encoding="utf-8")
        if not raw.startswith("---\n"):
            continue
        end_idx = raw.find("\n---\n", 4)
        if end_idx == -1:
            continue
        fm = raw[4:end_idx]
        body = raw[end_idx + 5 :]
        nid = p.stem
        want_pinned = nid in pinned_ids
        if want_pinned:
            matched += 1
        new_lines = []
        changed = False
        saw_pinned = False
        for ln in fm.splitlines():
            if ln.startswith("pinned:"):
                saw_pinned = True
                cur_val = ln.split(":", 1)[1].strip().lower() == "true"
                if cur_val != want_pinned:
                    changed = True
                new_lines.append(f"pinned: {'true' if want_pinned else 'false'}")
            else:
                new_lines.append(ln)
        if not saw_pinned and want_pinned:
            new_lines.append("pinned: true")
            changed = True
        if changed:
            updated += 1
            if not dry_run:
                atomic_write_bytes(p, ("---\n" + "\n".join(new_lines) + "\n---\n" + body).encode("utf-8"))
    print(
        json.dumps(
            {
                "ok": True,
                "vault": str(vault_dir),
                "apple_notes_pinned_found": len(pinned_ids),
                "matched_in_vault": matched,
                "updated_files": updated,
                "dry_run": dry_run,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Import Apple Notes into a BloodNote vault.")
    ap.add_argument(
        "--vault",
        default=os.path.expanduser("~/BloodNote"),
        help="Destination BloodNote vault directory (default: ~/BloodNote)",
    )
    ap.add_argument(
        "--include-deleted",
        action="store_true",
        help="Also import notes from Recently Deleted (default: skip)",
    )
    ap.add_argument(
        "--sync-pinned",
        action="store_true",
        help="Sync pinned flags from Apple Notes' NoteStore.sqlite (requires Full Disk Access)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Export and parse without writing to the vault",
    )
    args = ap.parse_args()

    vault_dir = Path(args.vault).expanduser().resolve()
    if args.sync_pinned:
        return sync_pinned_only(vault_dir, args.dry_run)

    pinned_ids_opt, pinned_status = read_apple_notes_pinned_ids()
    pinned_ids: set[str] = pinned_ids_opt or set()
    notes_dir = vault_dir / "notes"
    assets_dir = vault_dir / "assets"
    meta_dir = vault_dir / ".bloodnote"

    if not args.dry_run:
        notes_dir.mkdir(parents=True, exist_ok=True)
        assets_dir.mkdir(parents=True, exist_ok=True)
        meta_dir.mkdir(parents=True, exist_ok=True)

    tmp_dir = Path(tempfile.mkdtemp(prefix="bn_apple_import_"))
    jxa_file = tmp_dir / "export.js"
    jsonl_file = tmp_dir / "notes.jsonl"

    t0 = time.monotonic()
    try:
        jxa_file.write_text(JXA_EXPORT_SCRIPT, encoding="utf-8")
        proc = subprocess.run(
            [
                "/usr/bin/osascript",
                "-l",
                "JavaScript",
                str(jxa_file),
                str(jsonl_file),
                "1" if args.include_deleted else "0",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            sys.stderr.write(f"error: Apple Notes JXA export failed: {proc.stderr.strip()}\n")
            return 1

        jxa_stats = json.loads(proc.stdout.strip() or "{}")
        t_export = time.monotonic() - t0

        assets = AssetStore(vault_dir, dry_run=args.dry_run)
        imported = 0
        total_md_bytes = 0
        total_lines = 0
        folder_counts: dict[str, int] = {}
        largest: list[tuple[int, int, str]] = []  # (bytes, lines, folder)

        with jsonl_file.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                if not raw_line.strip():
                    continue
                rec: dict[str, Any] = json.loads(raw_line)
                core_id = str(rec.get("id") or "")
                digest = hashlib.sha256(core_id.encode("utf-8")).hexdigest()[:12]
                note_id = f"an-{digest}"

                title = str(rec.get("title") or "").replace("\r", " ").replace("\n", " ").strip()
                if not title:
                    title = "Untitled Note"

                folder = str(rec.get("folder") or "Notes").strip() or "Notes"
                created_at = int(rec.get("created_at") or int(time.time() * 1000))
                updated_at = int(rec.get("updated_at") or created_at)
                body_html = str(rec.get("body") or "")

                conv = AppleNotesHTMLToMarkdown(assets)
                conv.feed(body_html)
                conv.close()
                md_body = conv.get_markdown()

                # Ensure top heading if the body doesn't already start with one matching title
                first_nonempty = ""
                for ln in md_body.splitlines():
                    if ln.strip():
                        first_nonempty = ln.strip()
                        break
                if first_nonempty and not first_nonempty.startswith("#"):
                    # Promote first line to H1 only if it matches the Apple Notes title verbatim
                    if first_nonempty == title:
                        idx = md_body.find(first_nonempty)
                        if idx != -1:
                            md_body = md_body[:idx] + "# " + md_body[idx:]

                tags = extract_tags(md_body)
                fm = format_frontmatter(
                    note_id=note_id,
                    title=title,
                    folder=folder,
                    tags=tags,
                    created_at=created_at,
                    updated_at=updated_at,
                    pinned=(note_id in pinned_ids),
                )
                full_content = (fm + md_body).encode("utf-8")

                if not args.dry_run:
                    dest = notes_dir / f"{note_id}.md"
                    atomic_write_bytes(dest, full_content)

                imported += 1
                n_bytes = len(full_content)
                n_lines = full_content.count(b"\n") + 1
                total_md_bytes += n_bytes
                total_lines += n_lines
                folder_counts[folder] = folder_counts.get(folder, 0) + 1
                largest.append((n_bytes, n_lines, folder))

        largest.sort(reverse=True)
        elapsed = time.monotonic() - t0
        summary = {
            "vault": str(vault_dir),
            "dry_run": args.dry_run,
            "imported_notes": imported,
            "skipped_deleted": jxa_stats.get("skippedDeleted", 0),
            "skipped_locked": jxa_stats.get("skippedLocked", 0),
            "jxa_errors": jxa_stats.get("errors", 0),
            "folders": dict(sorted(folder_counts.items())),
            "assets_written": assets.written_count,
            "assets_deduplicated": assets.dedup_count,
            "assets_bytes": assets.total_bytes,
            "total_markdown_bytes": total_md_bytes,
            "total_lines": total_lines,
            "top_5_largest_notes": [
                {"bytes": b, "lines": ln, "folder": f} for b, ln, f in largest[:5]
            ],
            "export_seconds": round(t_export, 2),
            "total_seconds": round(elapsed, 2),
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
