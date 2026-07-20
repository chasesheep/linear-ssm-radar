#!/usr/bin/env python3
"""Ingest Codex deep_read papers: metadata into notes/papers/, PDFs into local_papers/.

Uses local review decisions from generate_radar_review (not Kimi recommended_action).
PDF filenames use a title slug (short title when available), not the arXiv id.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

import build_daily_reviews as daily
import generate_radar_review as review


ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|arxiv:)(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)
AUTO_START = "<!-- auto:start -->"
AUTO_END = "<!-- auto:end -->"
USER_AGENT = "linear-ssm-radar/fetch-deep-read (+local; research use)"


def parse_arxiv_id(event: dict) -> str:
    candidates = [
        review.norm(event.get("url")),
        review.norm((event.get("artifact") or {}).get("paper_url")),
    ]
    for value in candidates:
        if not value:
            continue
        match = ARXIV_ID_RE.search(value)
        if match:
            return match.group(1)
    return ""


def title_slug(title: str, *, max_len: int = 72) -> str:
    """Build a filesystem-safe short name from a paper title."""
    text = review.norm(title).strip()
    if not text:
        return "paper"
    if ":" in text:
        left = text.split(":", 1)[0].strip()
        if 2 <= len(left) <= 48:
            text = left
    slug = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
        if "-" in slug:
            slug = slug.rsplit("-", 1)[0]
    return slug or "paper"


def pdf_filename(title: str, arxiv_id: str, reserved: set[str]) -> str:
    slug = title_slug(title)
    name = f"{slug}.pdf"
    if name in reserved:
        name = f"{slug}--{arxiv_id}.pdf"
    reserved.add(name)
    return name


def yaml_escape(value: object) -> str:
    text = "" if value is None else str(value)
    if text == "":
        return '""'
    if any(ch in text for ch in (":", "#", "{", "}", "[", "]", ",", "&", "*", "?", "|", ">", "<", "!", "%", "@", "`", "\n", '"', " ")):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def yaml_list(values: list[str]) -> str:
    if not values:
        return "[]"
    items = ", ".join(yaml_escape(v) for v in values)
    return f"[{items}]"


def is_paper_event(event: dict) -> bool:
    event_type = review.norm(event.get("event_type")).lower()
    if event_type == "paper":
        return True
    return bool(parse_arxiv_id(event))


def build_frontmatter(
    *,
    arxiv_id: str,
    event: dict,
    item: review.Review,
    radar_date: str,
    source_event_file: str,
    pdf_rel: str,
    pdf_status: str,
) -> str:
    authors = event.get("authors") or []
    if not isinstance(authors, list):
        authors = [str(authors)]
    authors = [str(a) for a in authors if str(a).strip()]
    url = review.norm(event.get("url")) or f"https://arxiv.org/abs/{arxiv_id}"
    lines = [
        "---",
        f"arxiv_id: {yaml_escape(arxiv_id)}",
        f"title: {yaml_escape(event.get('title') or '')}",
        f"url: {yaml_escape(url)}",
        f"authors: {yaml_list(authors)}",
        f"radar_date: {yaml_escape(radar_date)}",
        f"event_id: {yaml_escape(event.get('event_id') or '')}",
        "decision: deep_read",
        f"pdf_local: {yaml_escape(pdf_rel)}",
        f"pdf_status: {yaml_escape(pdf_status)}",
        f"source_event_file: {yaml_escape(source_event_file)}",
        f"recommended_action: {yaml_escape(item.recommended_action)}",
        "---",
        "",
    ]
    return "\n".join(lines)


def build_auto_body(event: dict, item: review.Review) -> str:
    title = review.norm(event.get("title")) or "(untitled)"
    take = item.quick_summary or item.reason or ""
    why = item.impact or item.quality or item.reason or ""
    next_step = item.next_step or item.recommended_action or "deep_read"
    abstract = review.norm(event.get("abstract_or_snippet"))
    parts = [
        AUTO_START,
        f"# {title}",
        "",
        "## One-line take",
        "",
        take or "_No summary yet._",
        "",
        "## Why deep-read",
        "",
        why or "_No rationale yet._",
        "",
        "## Recommended next action",
        "",
        next_step,
        "",
    ]
    if abstract:
        parts.extend(["## Abstract / snippet", "", abstract, ""])
    parts.append(AUTO_END)
    parts.append("")
    return "\n".join(parts)


def split_existing_note(text: str) -> tuple[str, str]:
    """Return (manual_tail_after_auto_end, full_text_if_unstructured)."""
    if AUTO_START in text and AUTO_END in text:
        after = text.split(AUTO_END, 1)[1]
        return after.lstrip("\n"), ""
    if text.strip().startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            return parts[2].lstrip("\n"), ""
    return "", text


def read_existing_pdf_rel(note_path: Path) -> str:
    if not note_path.exists():
        return ""
    text = note_path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("pdf_local:"):
            return line.split(":", 1)[1].strip().strip('"')
    return ""


def resolve_pdf_path(
    pdf_dir: Path,
    *,
    arxiv_id: str,
    title: str,
    note_path: Path,
    reserved: set[str],
) -> Path:
    """Prefer existing note path / legacy arxiv id file; otherwise title slug."""
    existing_rel = read_existing_pdf_rel(note_path)
    if existing_rel:
        candidate = Path(existing_rel)
        if not candidate.is_absolute():
            # relative to repo root: local_papers/...
            # pdf_dir is repo/local_papers
            name = candidate.name
            path = pdf_dir / name
            if path.exists():
                reserved.add(name)
                return path
            reserved.add(name)
            return path

    legacy = pdf_dir / f"{arxiv_id}.pdf"
    name = pdf_filename(title, arxiv_id, reserved)
    dest = pdf_dir / name
    if legacy.exists() and legacy.resolve() != dest.resolve():
        if dest.exists():
            return dest
        legacy.rename(dest)
        print(f"renamed {legacy.name} -> {dest.name}")
    return dest


def write_note(
    path: Path,
    *,
    arxiv_id: str,
    event: dict,
    item: review.Review,
    radar_date: str,
    source_event_file: str,
    pdf_rel: str,
    pdf_status: str,
    dry_run: bool,
) -> None:
    frontmatter = build_frontmatter(
        arxiv_id=arxiv_id,
        event=event,
        item=item,
        radar_date=radar_date,
        source_event_file=source_event_file,
        pdf_rel=pdf_rel,
        pdf_status=pdf_status,
    )
    auto_body = build_auto_body(event, item)
    manual_tail = ""
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        manual_tail, unstructured = split_existing_note(existing)
        if unstructured and AUTO_START not in unstructured:
            manual_tail = "\n\n## Prior note content\n\n" + unstructured.strip() + "\n"
    content = frontmatter + auto_body
    if manual_tail:
        content = content.rstrip() + "\n\n" + manual_tail.lstrip()
        if not content.endswith("\n"):
            content += "\n"
    if dry_run:
        print(f"[dry-run] write {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"wrote {path}")


def download_pdf(arxiv_id: str, dest: Path, *, dry_run: bool) -> str:
    if dest.exists() and dest.stat().st_size > 0:
        return "present"
    urls = (
        f"https://export.arxiv.org/pdf/{arxiv_id}.pdf",
        f"https://arxiv.org/pdf/{arxiv_id}.pdf",
    )
    if dry_run:
        print(f"[dry-run] download {urls[0]} -> {dest}")
        return "missing"
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_error = ""
    for url in urls:
        for attempt in range(1, 4):
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = resp.read()
                if not data.startswith(b"%PDF"):
                    last_error = "response is not a PDF"
                    continue
                dest.write_bytes(data)
                print(f"downloaded {dest} ({len(data)} bytes)")
                return "present"
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = str(exc)
                print(f"retry {arxiv_id} ({url} attempt {attempt}): {exc}", file=sys.stderr)
    print(f"failed {arxiv_id}: {last_error}", file=sys.stderr)
    return "failed"


def collect_deep_reads(
    repo_root: Path,
    *,
    only_date: str = "",
    since: str = "",
) -> list[tuple[str, Path, dict, review.Review]]:
    by_date = daily.discover_event_files(repo_root)
    seen_by_key: dict[str, str] = {}
    hits: list[tuple[str, Path, dict, review.Review]] = []
    for date, path in by_date.items():
        events, reviews = daily.review_file(path, seen_by_key=seen_by_key, current_date=date)
        if only_date and date != only_date:
            continue
        if since and date < since:
            continue
        for event in events:
            item = reviews[event["_review_key"]]
            if item.decision != "deep_read":
                continue
            if not is_paper_event(event):
                continue
            if event.get("_seen_before_date"):
                continue
            hits.append((date, path, event, item))
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=".", help="Repository root.")
    parser.add_argument("--date", default="", help="Only process YYYY-MM-DD.")
    parser.add_argument("--since", default="", help="Process dates on/after YYYY-MM-DD.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without writing.")
    parser.add_argument("--skip-download", action="store_true", help="Write metadata only.")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    notes_dir = repo_root / "notes" / "papers"
    pdf_dir = repo_root / "local_papers"
    reserved: set[str] = {p.name for p in pdf_dir.glob("*.pdf")} if pdf_dir.exists() else set()

    hits = collect_deep_reads(repo_root, only_date=args.date, since=args.since)
    if not hits:
        print("no deep_read papers matched")
        return 0

    for radar_date, source_path, event, item in hits:
        arxiv_id = parse_arxiv_id(event)
        if not arxiv_id:
            title = (event.get("title") or "")[:80]
            print(f"skip (no arxiv id): {radar_date} {title}", file=sys.stderr)
            continue
        title = review.norm(event.get("title")) or arxiv_id
        rel_source = source_path.resolve().relative_to(repo_root).as_posix()
        note_path = notes_dir / f"{arxiv_id}.md"
        pdf_path = resolve_pdf_path(
            pdf_dir,
            arxiv_id=arxiv_id,
            title=title,
            note_path=note_path,
            reserved=reserved,
        )
        pdf_rel = f"local_papers/{pdf_path.name}"
        if args.skip_download:
            pdf_status = "present" if pdf_path.exists() and pdf_path.stat().st_size > 0 else "missing"
        else:
            pdf_status = download_pdf(arxiv_id, pdf_path, dry_run=args.dry_run)
        write_note(
            note_path,
            arxiv_id=arxiv_id,
            event=event,
            item=item,
            radar_date=radar_date,
            source_event_file=rel_source,
            pdf_rel=pdf_rel,
            pdf_status=pdf_status,
            dry_run=args.dry_run,
        )
        print(f"ok {arxiv_id} pdf={pdf_path.name} status={pdf_status}")

    print(f"done: {len(hits)} deep_read paper(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
