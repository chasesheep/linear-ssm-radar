#!/usr/bin/env python3
"""Miss Audit: Cross-validation scanner for the research radar.

Uses targeted keyword queries (complementary to daily_scan's wide category recall)
to catch papers that may have slipped through due to:
- API pagination boundaries
- Variant terminology not caught by normalization
- Timing gaps between scans

Run after daily_scan.py to produce a miss report.
"""
import os, sys, json, re, urllib.request, urllib.parse, time
from datetime import datetime, timezone, timedelta

REPO_DIR = "/root/linear-ssm-radar"
SEEN_IDS_FILE = f"{REPO_DIR}/data/source_state/seen_ids_7d.json"
REPORT_DIR = f"{REPO_DIR}/reports/miss_audit"
TODAY = os.environ.get("RADAR_DATE", datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"))

# Import normalization + scoring from daily_scan
sys.path.insert(0, f"{REPO_DIR}/scripts")
from daily_scan import normalize_text, score_paper, classify_action, arxiv_api, parse_arxiv_feed

# Targeted queries: variant terminology that daily_scan's wide recall + normalization
# should catch, but we double-check here with explicit queries as a safety net.
AUDIT_QUERIES = [
    'all:"linearization" OR all:"linearizing" OR all:"linearized transformer"',
    'all:"post-hoc" OR all:"post hoc" OR all:"posthoc"',
    'all:"delta-style" OR all:"delta style" OR all:"delta network"',
    'all:"frozen backbone" OR all:"frozen-backbone" OR all:"without training"',
    'all:"cache routing" OR all:"fixed-budget cache" OR all:"cache eviction"',
    'all:"attention replacement" OR all:"attention substitute" OR all:"softmax-free"',
    'all:"state update" OR all:"state transition" OR all:"recurrent update"',
    'all:"gated linear attention" OR all:"flash linear attention" OR all:"chunkwise"',
    # Residual-stream / Hyper-Connections family (HC, mHC, xHC). Wide recall may
    # fetch these, but keyword scoring previously dropped them as ignore while
    # still marking them seen — compare against reported raw_events, not only seen_ids.
    'all:"hyper-connection" OR all:"hyper-connections" OR all:"hyper connections"',
    'all:"manifold-constrained" OR all:"manifold constrained" OR all:"expanded hyper"',
    'all:"residual stream" OR all:"residual-stream" OR all:"residual stream expansion"',
]

def load_seen_ids():
    """Load seen IDs from daily_scan's persistent store."""
    if not os.path.exists(SEEN_IDS_FILE):
        return set()
    try:
        with open(SEEN_IDS_FILE) as f:
            data = json.load(f)
        cutoff = datetime.now(timezone.utc).timestamp() - 7 * 24 * 3600
        return {k for k, v in data.items() if isinstance(v, (int, float)) and v > cutoff}
    except Exception as e:
        print(f"Warning: could not load seen_ids: {e}")
        return set()


def load_reported_arxiv_ids(days=14):
    """IDs actually written to daily raw_events (not merely fetched+ignored)."""
    reported = set()
    raw_dir = os.path.join(REPO_DIR, "data", "raw_events")
    if not os.path.isdir(raw_dir):
        return reported
    cutoff = datetime.strptime(TODAY, "%Y-%m-%d") - timedelta(days=days)
    arxiv_id_re = re.compile(r"(\d{4}\.\d{4,5})")
    for name in os.listdir(raw_dir):
        if not name.endswith(".jsonl"):
            continue
        date_str = name[:-6]
        try:
            file_date = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            continue
        if file_date < cutoff:
            continue
        path = os.path.join(raw_dir, name)
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    for field in (obj.get("url"), obj.get("event_id"), (obj.get("artifact") or {}).get("paper_url")):
                        if not field:
                            continue
                        m = arxiv_id_re.search(str(field))
                        if m:
                            reported.add(m.group(1))
                            # Also keep versioned forms that may appear in feeds.
                            reported.add(m.group(0))
        except OSError as e:
            print(f"Warning: could not read {path}: {e}")
    return reported


def normalize_arxiv_id(arxiv_id: str) -> str:
    return arxiv_id.split("v")[0].strip()


def main():
    print(f"=== Miss Audit: {TODAY} ===\n")
    
    seen_ids = load_seen_ids()
    reported_ids = {normalize_arxiv_id(x) for x in load_reported_arxiv_ids()}
    print(f"Loaded {len(seen_ids)} IDs from daily_scan dedup store")
    print(f"Loaded {len(reported_ids)} arXiv IDs from reported raw_events")
    
    # Run targeted queries
    print("\nRunning targeted audit queries...")
    audit_entries = []
    seen_audit = set()
    
    for q in AUDIT_QUERIES:
        print(f"   Query: {q[:60]}...")
        xml = arxiv_api(q, max_results=50)
        entries = parse_arxiv_feed(xml)
        for e in entries:
            if e["id"] not in seen_audit:
                seen_audit.add(e["id"])
                e["scores"] = score_paper(e)
                e["action"] = classify_action(e["scores"])
                audit_entries.append(e)
        time.sleep(3)
    
    print(f"\nAudit fetched {len(audit_entries)} unique papers")
    
    # Filter to last 7 days and non-ignore
    cutoff = datetime.strptime(TODAY, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc) - timedelta(days=7)
    candidates = []
    for e in audit_entries:
        try:
            pub = datetime.fromisoformat(e["published"].replace('Z', '+00:00'))
            if pub >= cutoff and e["action"] != "ignore":
                candidates.append(e)
        except:
            pass
    
    print(f"Relevant candidates (7d, non-ignore): {len(candidates)}")
    
    # Identify misses: relevant papers never written to raw_events.
    # Important: daily_scan may fetch a paper, mark it seen, then drop it as
    # ignore — those must still count as audit misses.
    misses = []
    scored_away = []
    for e in candidates:
        eid = normalize_arxiv_id(e["id"])
        if eid in reported_ids:
            continue
        misses.append(e)
        if eid in {normalize_arxiv_id(x) for x in seen_ids} or eid in seen_ids or e["id"] in seen_ids:
            scored_away.append(e)
    
    # Also flag "watch" tier papers that were missed — they might have been filtered
    # out by daily_scan's scoring but caught by our explicit variant queries
    watch_misses = [e for e in misses if e["action"] == "watch"]
    read_misses = [e for e in misses if e["action"] in ("read", "deep_read")]
    
    print(f"Misses (not in reported raw_events): {len(misses)}")
    print(f"  - read/deep_read: {len(read_misses)}")
    print(f"  - watch: {len(watch_misses)}")
    print(f"  - of which fetched-but-scored-away: {len(scored_away)}")
    
    # Write report
    os.makedirs(REPORT_DIR, exist_ok=True)
    report_path = f"{REPORT_DIR}/{TODAY}.md"
    
    with open(report_path, "w") as f:
        f.write(f"# Miss Audit Report — {TODAY}\n\n")
        f.write(f"*Audit time: {datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')} CST*\n\n")
        f.write(f"- Daily scan dedup store: {len(seen_ids)} IDs\n")
        f.write(f"- Reported raw_events arXiv IDs: {len(reported_ids)}\n")
        f.write(f"- Audit queries: {len(AUDIT_QUERIES)} targeted queries\n")
        f.write(f"- Audit candidates: {len(candidates)} relevant papers (7d)\n")
        f.write(f"- **Misses: {len(misses)}** (fetched-but-scored-away: {len(scored_away)})\n\n")
        
        if read_misses:
            f.write("## ⚠️ HIGH-PRIORITY MISSES (read / deep_read tier)\n\n")
            for i, e in enumerate(read_misses, 1):
                f.write(f"### {i}. {e['title']}\n")
                f.write(f"- **arXiv ID:** {e['id']}\n")
                f.write(f"- **URL:** {e['url']}\n")
                f.write(f"- **Published:** {e['published'][:10]}\n")
                f.write(f"- **Score:** total={e['scores']['total']}, scope={e['scores']['scope_match']}, tech={e['scores']['technical_signal']}, relation={e['scores']['relation_to_our_work']}\n")
                f.write(f"- **Action:** {e['action']}\n")
                f.write(f"- **Why missed:** Not in daily_scan seen_ids — likely fell through wide-recall pagination or timing gap\n")
                f.write(f"- **Abstract:** {e['summary'][:300]}...\n\n")
        else:
            f.write("## HIGH-PRIORITY MISSES\n\n")
            f.write("No read/deep_read tier misses detected.\n\n")
        
        if watch_misses:
            f.write("## 📋 WATCH-TIER MISSES\n\n")
            for e in watch_misses:
                f.write(f"- [{e['title']}]({e['url']}) — score: {e['scores']['total']}, scope: {e['scores']['scope_match']}\n")
            f.write("\n")
        
        if not misses:
            f.write("## Result\n\n")
            f.write("✅ No misses detected. Daily_scan wide recall + normalization appears to be covering the targeted variant terminology.\n\n")
        
        f.write("## Audit queries used\n\n")
        for q in AUDIT_QUERIES:
            f.write(f"- `{q}`\n")
        f.write("\n")
        
        f.write("## Recommendations\n\n")
        if read_misses:
            f.write("1. **Review high-priority misses above** — consider adding missed paper IDs to today's raw_events manually\n")
            f.write("2. If misses are frequent, widen daily_scan batch_size or check for API errors\n")
        else:
            f.write("1. No action needed — coverage looks good\n")
        f.write("3. Consider adding new variant terms to TERM_ALIASES if recurring misses share a pattern\n")
    
    print(f"\nReport written: {report_path}")
    
    # Also write a machine-readable JSONL of misses for potential auto-ingestion
    if misses:
        miss_jsonl = f"{REPORT_DIR}/{TODAY}_misses.jsonl"
        with open(miss_jsonl, "w") as f:
            for e in misses:
                f.write(json.dumps({
                    "id": e["id"],
                    "title": e["title"],
                    "url": e["url"],
                    "published": e["published"],
                    "scores": e["scores"],
                    "action": e["action"],
                    "summary": e["summary"][:500],
                }, ensure_ascii=False) + "\n")
        print(f"Miss JSONL written: {miss_jsonl}")

if __name__ == "__main__":
    main()
