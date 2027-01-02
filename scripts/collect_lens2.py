#!/usr/bin/env python3
"""Lens 2 weekly paper collector (microbiome and cancer).

Collects NEW papers that cite the lens 2 seed papers (Semantic Scholar
/paper/{id}/citations and OpenAlex filter=cites:), published in the last
N days, merges them by DOI, drops papers already published in an earlier
weekly list, marks papers that name one of the 57 repurposed drugs
(drug_match; these belong to lens 1 and get only a link on lens 2), and
writes:

  data/weekly/YYYY-Www.json   the week's list (max_per_week papers)
  data/seen.json              key -> week it was published
  data/backlog.json           matched papers carried over to later weeks

API keys come only from the environment (S2_API_KEY, OPENALEX_API_KEY)
and are never printed or written.
"""

import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config", "lens2.json")
DATA_DIR = os.path.join(ROOT, "data")
WEEKLY_DIR = os.path.join(DATA_DIR, "weekly")
SEEN_PATH = os.path.join(DATA_DIR, "seen.json")
BACKLOG_PATH = os.path.join(DATA_DIR, "backlog.json")

S2_PAPER = "https://api.semanticscholar.org/graph/v1/paper/"
OA_WORKS = "https://api.openalex.org/works"
S2_FIELDS = "paperId,externalIds,title,abstract,venue,publicationDate,year,authors,url"
OA_SELECT = ("id,doi,display_name,publication_date,authorships,"
             "primary_location,abstract_inverted_index,ids")
OA_MAX_PAGES = int(os.environ.get("OA_MAX_PAGES", "50"))      # 200 per page
TZ = ZoneInfo("Australia/Sydney")
USER_AGENT = "microbiome-cancer-briefings-lens2/1.0"


# ---------- helpers ----------

def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def http_get(url, headers=None, retries=5):
    headers = dict(headers or {})
    headers.setdefault("User-Agent", USER_AGENT)
    delay = 2.0
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            # Never echo the URL: OpenAlex carries the key in the query string.
            raise RuntimeError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}") from None
        except urllib.error.URLError as e:
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise RuntimeError(f"network error for {urllib.parse.urlsplit(url).netloc}: {e.reason}") from None


def norm_doi(doi):
    if not doi:
        return None
    d = doi.strip().lower()
    for p in ("https://doi.org/", "http://doi.org/", "doi:"):
        if d.startswith(p):
            d = d[len(p):]
    return d or None


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def term_regex(term):
    """Whole-word match; a trailing * matches any word ending (malignan* -> malignant, malignancy)."""
    prefix = term.endswith("*")
    words = [re.escape(w) for w in term.rstrip("*").lower().split()]
    tail = r"\w*" if prefix else r"\b"
    return re.compile(r"\b" + r"[\s\-]+".join(words) + tail, re.I)


def iso_week_label(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ---------- Semantic Scholar ----------

def s2_record(x):
    ext = x.get("externalIds") or {}
    return {
        "title": x.get("title"),
        "authors": [a.get("name") for a in (x.get("authors") or []) if a.get("name")],
        "venue": x.get("venue") or None,
        "publication_date": x.get("publicationDate") or (str(x["year"]) if x.get("year") else None),
        "doi": norm_doi(ext.get("DOI")),
        "s2_paper_id": x.get("paperId"),
        "openalex_id": None,
        "abstract": x.get("abstract"),
        "url": x.get("url"),
        "sources": ["semanticscholar"],
    }


def s2_citations(seed_id, start, end, key, stats):
    """All papers citing seed_id, kept only if publicationDate is inside the window."""
    headers = {"x-api-key": key} if key else {}
    recs, offset, undated = [], 0, 0
    while True:
        url = (S2_PAPER + urllib.parse.quote(seed_id) + "/citations?" +
               urllib.parse.urlencode({"fields": S2_FIELDS, "limit": 1000, "offset": offset}))
        data = http_get(url, headers)
        time.sleep(1.1)
        rows = data.get("data") or []
        for c in rows:
            p = c.get("citingPaper") or {}
            pd = p.get("publicationDate")
            if not pd:
                undated += 1
                continue
            if start.isoformat() <= pd <= end.isoformat():
                recs.append(s2_record(p))
        nxt = data.get("next")
        if not rows or nxt is None or nxt + 1000 > 10000:
            break
        offset = nxt
    stats["s2_citing_undated_skipped"] = stats.get("s2_citing_undated_skipped", 0) + undated
    return recs


def resolve_seeds(cfg, s2_key, oa_key):
    """Fill s2_paper_id / openalex_id for seeds that have none, once. Returns True if config changed."""
    changed = False
    headers = {"x-api-key": s2_key} if s2_key else {}
    for s in cfg.get("seeds", []):
        if not s.get("s2_paper_id"):
            m = None
            fields = "paperId,title,year,externalIds,citationCount"
            if s.get("doi"):
                try:
                    m = http_get(S2_PAPER + "DOI:" + urllib.parse.quote(s["doi"], safe="/") + "?" +
                                 urllib.parse.urlencode({"fields": fields}), headers)
                    s["s2_resolved_by"] = "doi"
                except RuntimeError as e:
                    s["s2_resolve_error"] = str(e)
                time.sleep(1.1)
            if not m:
                try:
                    url = S2_PAPER + "search/match?" + urllib.parse.urlencode({"query": s["title"], "fields": fields})
                    m = (http_get(url, headers).get("data") or [None])[0]
                    if m:
                        s["s2_resolved_by"] = "title"
                except RuntimeError as e:
                    s["s2_resolve_error"] = str(e)
                time.sleep(1.1)
            if m:
                s["s2_paper_id"] = m.get("paperId")
                s["s2_matched_title"] = m.get("title")
                s["year"] = m.get("year")
                s["s2_citation_count"] = m.get("citationCount")
                doi = norm_doi((m.get("externalIds") or {}).get("DOI"))
                if doi and not s.get("doi"):
                    s["doi"] = doi
                s["s2_doi_mismatch"] = bool(doi and s.get("doi") and doi != norm_doi(s["doi"]))
                s.pop("s2_resolve_error", None)
                changed = True
        if not s.get("openalex_id"):
            w = None
            try:
                if s.get("doi"):
                    p = {"select": "id,display_name,publication_year,cited_by_count"}
                    if oa_key:
                        p["api_key"] = oa_key
                    w = http_get(OA_WORKS + "/doi:" + urllib.parse.quote(s["doi"], safe="/") + "?" + urllib.parse.urlencode(p))
                else:
                    p = {"search": s["title"], "per-page": 1, "select": "id,display_name,publication_year,cited_by_count"}
                    if oa_key:
                        p["api_key"] = oa_key
                    w = (http_get(OA_WORKS + "?" + urllib.parse.urlencode(p)).get("results") or [None])[0]
            except RuntimeError as e:
                s["openalex_resolve_error"] = str(e)
            if w:
                s["openalex_id"] = w.get("id")
                s["openalex_matched_title"] = w.get("display_name")
                s["openalex_cited_by_count"] = w.get("cited_by_count")
                s.pop("openalex_resolve_error", None)
                changed = True
        want = norm_title(s["title"])
        s["title_mismatch"] = any(
            s.get(f) and norm_title(s[f]) != want for f in ("s2_matched_title", "openalex_matched_title"))
    return changed


# ---------- OpenAlex ----------

def oa_abstract(inv):
    if not inv:
        return None
    pos = []
    for word, idxs in inv.items():
        for i in idxs:
            pos.append((i, word))
    pos.sort()
    return " ".join(w for _, w in pos) or None


def oa_record(x):
    loc = x.get("primary_location") or {}
    src = loc.get("source") or {}
    return {
        "title": x.get("display_name"),
        "authors": [(a.get("author") or {}).get("display_name")
                    for a in (x.get("authorships") or []) if (a.get("author") or {}).get("display_name")],
        "venue": src.get("display_name"),
        "publication_date": x.get("publication_date"),
        "doi": norm_doi(x.get("doi")),
        "s2_paper_id": None,
        "openalex_id": x.get("id"),
        "abstract": oa_abstract(x.get("abstract_inverted_index")),
        "url": x.get("doi") or loc.get("landing_page_url") or x.get("id"),
        "sources": ["openalex"],
    }


def oa_citations(work_id, start, end, key):
    wid = work_id.rsplit("/", 1)[-1]
    filt = f"cites:{wid},from_publication_date:{start.isoformat()},to_publication_date:{end.isoformat()}"
    out, cursor, pages = [], "*", 0
    while cursor and pages < OA_MAX_PAGES:
        p = {"filter": filt, "select": OA_SELECT, "per-page": 200, "cursor": cursor}
        if key:
            p["api_key"] = key
        data = http_get(OA_WORKS + "?" + urllib.parse.urlencode(p))
        pages += 1
        res = data.get("results") or []
        out.extend(res)
        cursor = (data.get("meta") or {}).get("next_cursor") if res else None
        time.sleep(0.2)
    return [oa_record(x) for x in out]


# ---------- merge / filter ----------

def key_of(r):
    if r.get("doi"):
        return "doi:" + r["doi"]
    if r.get("s2_paper_id"):
        return "s2:" + r["s2_paper_id"]
    if r.get("openalex_id"):
        return "oa:" + r["openalex_id"].rsplit("/", 1)[-1]
    return "title:" + norm_title(r.get("title"))


def alt_keys(r):
    ks = {key_of(r)}
    if r.get("s2_paper_id"):
        ks.add("s2:" + r["s2_paper_id"])
    if r.get("openalex_id"):
        ks.add("oa:" + r["openalex_id"].rsplit("/", 1)[-1])
    if r.get("doi"):
        ks.add("doi:" + r["doi"])
    for d in r.get("other_dois") or []:
        ks.add("doi:" + d)
    for o in r.get("_other_ids") or []:
        if o.get("s2"):
            ks.add("s2:" + o["s2"])
        if o.get("oa"):
            ks.add("oa:" + o["oa"].rsplit("/", 1)[-1])
    return ks


def merge_into(a, b):
    for f in ("title", "venue", "publication_date", "doi", "s2_paper_id", "openalex_id", "abstract", "url"):
        if not a.get(f) and b.get(f):
            a[f] = b[f]
    if len(b.get("authors") or []) > len(a.get("authors") or []):
        a["authors"] = b["authors"]
    a["sources"] = sorted(set(a.get("sources", [])) | set(b.get("sources", [])))
    a["cited_seeds"] = sorted(set(a.get("cited_seeds") or []) | set(b.get("cited_seeds") or []))
    return a


def dedupe(recs):
    uniq = {}
    for r in recs:
        k = key_of(r)
        if k in uniq:
            merge_into(uniq[k], r)
        else:
            uniq[k] = r
    return list(uniq.values())


def merge(s2, oa, stats):
    s2, oa = dedupe(s2), dedupe(oa)
    stats["s2_unique"] = len(s2)
    stats["openalex_unique"] = len(oa)
    by_doi, by_title, merged = {}, {}, []
    for r in s2:
        merged.append(r)
        if r["doi"]:
            by_doi.setdefault(r["doi"], r)
        by_title.setdefault(norm_title(r["title"]), r)
    doi_overlap = title_overlap = 0
    for r in oa:
        if r["doi"] and r["doi"] in by_doi:
            merge_into(by_doi[r["doi"]], r)
            doi_overlap += 1
        elif not r["doi"] and norm_title(r["title"]) in by_title and norm_title(r["title"]):
            merge_into(by_title[norm_title(r["title"])], r)
            title_overlap += 1
        else:
            merged.append(r)
            if r["doi"]:
                by_doi.setdefault(r["doi"], r)
    # collapse duplicates inside a single source
    uniq = {}
    for r in merged:
        k = key_of(r)
        if k in uniq:
            merge_into(uniq[k], r)
        else:
            uniq[k] = r
    stats["overlap_by_doi"] = doi_overlap
    stats["overlap_by_title_no_doi"] = title_overlap
    return list(uniq.values())


PREPRINT_DOI_PREFIXES = ("10.21203/", "10.1101/", "10.20944/", "10.2139/", "10.22541/", "10.31219/", "10.36227/", "10.48550/")


def is_preprint(r):
    return bool(r.get("doi")) and r["doi"].startswith(PREPRINT_DOI_PREFIXES)


def dedupe_titles(pool):
    """Merge records whose normalized titles are equal (e.g. preprint + journal version).
    The journal version (non-preprint DOI) is kept; other DOIs go to other_dois."""
    groups = {}
    for k, r in pool.items():
        t = norm_title(r.get("title"))
        groups.setdefault(t or k, []).append(r)
    out, merged_log = {}, []
    for t, rs in groups.items():
        if len(rs) == 1:
            out[key_of(rs[0])] = rs[0]
            continue
        rs.sort(key=lambda r: (is_preprint(r), not r.get("doi"), -len(r.get("sources", []))))
        main, others = rs[0], rs[1:]
        extra = set(main.get("other_dois") or [])
        for o in others:
            if o.get("doi") and o["doi"] != main.get("doi"):
                extra.add(o["doi"])
            extra |= set(o.get("other_dois") or [])
            keep_doi, keep_s2, keep_oa = main.get("doi"), main.get("s2_paper_id"), main.get("openalex_id")
            merge_into(main, o)
            main["doi"] = keep_doi or main.get("doi")
            if keep_s2:
                main["s2_paper_id"] = keep_s2
            if keep_oa:
                main["openalex_id"] = keep_oa
            main.setdefault("_other_ids", []).append({"s2": o.get("s2_paper_id"), "oa": o.get("openalex_id")})
        main["other_dois"] = sorted(extra)
        merged_log.append({"title": main.get("title"), "kept_doi": main.get("doi"), "merged_dois": sorted(extra)})
        out[key_of(main)] = main
    return out, merged_log


def annotate(r, microbe_rx, cancer_rx, exclude_rx, drug_rx):
    text = " ".join(filter(None, [r.get("title"), r.get("abstract")]))
    r["matched_terms"] = sorted({t for t, rx in microbe_rx + cancer_rx if rx.search(text)})
    r["excluded_by"] = sorted({t for t, rx in exclude_rx if rx.search(text)})
    r["has_microbe_term"] = any(rx.search(text) for _, rx in microbe_rx)
    r["has_cancer_term"] = any(rx.search(text) for _, rx in cancer_rx)
    r["drug_match"] = sorted({d for d, rxs in drug_rx if any(rx.search(text) for rx in rxs)})
    r["lens1_candidate"] = bool(r["drug_match"])
    return r


# ---------- main ----------

def main():
    cfg = load_json(CONFIG_PATH, None)
    if not cfg:
        sys.exit("config/lens2.json missing")
    s2_key = os.environ.get("S2_API_KEY", "").strip()
    oa_key = os.environ.get("OPENALEX_API_KEY", "").strip()

    now = dt.datetime.now(TZ)
    today = now.date()
    week = os.environ.get("WEEK_LABEL") or iso_week_label(today)
    start = today - dt.timedelta(days=int(cfg.get("window_days", 30)))
    stats = {"s2_key_present": bool(s2_key), "openalex_key_present": bool(oa_key)}
    stats["routes"] = {"seed_citations": True, "keyword_search": False}

    # --- new papers citing the seed papers ---
    if resolve_seeds(cfg, s2_key, oa_key):
        save_json(CONFIG_PATH, cfg)
    s2_all, oa_all, per_seed = [], [], []
    for i, seed in enumerate(cfg.get("seeds", []), 1):
        label = seed.get("label") or f"S{i}"
        seed["label"] = label
        s2r = s2_citations(seed["s2_paper_id"], start, today, s2_key, stats) if seed.get("s2_paper_id") else []
        oar = oa_citations(seed["openalex_id"], start, today, oa_key) if seed.get("openalex_id") else []
        for r in s2r + oar:
            r["cited_seeds"] = [label]
        u = merge([dict(r) for r in s2r], [dict(r) for r in oar], {})
        per_seed.append({"seed": label, "title": seed["title"], "s2": len(dedupe(list(s2r))),
                         "openalex": len(dedupe(list(oar))), "unique": len(u)})
        s2_all += s2r
        oa_all += oar
    save_json(CONFIG_PATH, cfg)
    stats["citations_per_seed"] = per_seed

    candidates = merge(s2_all, oa_all, stats)
    stats["merged_unique"] = len(candidates)

    # idempotent re-run of the same week: treat that week's papers as unseen again
    weekly_path = os.path.join(WEEKLY_DIR, f"{week}.json")
    seen = load_json(SEEN_PATH, {})
    seen = {k: v for k, v in seen.items() if v != week}
    previous_same_week = load_json(weekly_path, {}).get("papers", [])
    backlog = load_json(BACKLOG_PATH, {"papers": []}).get("papers", [])

    pool = {}
    for r in candidates:
        pool[key_of(r)] = r
    for r in previous_same_week + backlog:
        k = key_of(r)
        if k in pool:
            merge_into(pool[k], r)
            if r.get("first_seen_week"):
                pool[k]["first_seen_week"] = min(r["first_seen_week"], pool[k].get("first_seen_week") or r["first_seen_week"])
        else:
            pool[k] = r

    pool, title_merges = dedupe_titles(pool)
    stats["title_dedupe_merged"] = title_merges

    microbe_rx = [(t, term_regex(t)) for t in cfg.get("microbe_terms", [])]
    cancer_rx = [(t, term_regex(t)) for t in cfg.get("cancer_terms", [])]
    exclude_rx = [(t, term_regex(t)) for t in cfg.get("exclude_terms", [])]
    drug_rx = [(d["drug"], [term_regex(t) for t in d["terms"]]) for d in cfg.get("drugs", [])]

    seed_require = {}
    for s in cfg.get("seeds", []):
        if s.get("require_terms"):
            seed_require[s["label"]] = [term_regex(t) for t in s["require_terms"]]
    dropped_by_seed_rule = {lab: 0 for lab in seed_require}
    dropped_no_valid_seed = 0

    require_both = bool(cfg.get("require_cancer_and_microbe_terms", True))
    topic_dropped = []
    fresh, already_seen, excluded = [], 0, 0
    seen_keys = set(seen)
    for k, r in pool.items():
        if alt_keys(r) & seen_keys:
            already_seen += 1
            continue
        annotate(r, microbe_rx, cancer_rx, exclude_rx, drug_rx)
        if r["excluded_by"]:
            excluded += 1
            continue
        if require_both and not (r["has_cancer_term"] and r["has_microbe_term"]):
            topic_dropped.append({"title": r.get("title"), "doi": r.get("doi"),
                                  "has_cancer_term": r["has_cancer_term"], "has_microbe_term": r["has_microbe_term"],
                                  "has_abstract": bool(r.get("abstract"))})
            continue
        text = " ".join(filter(None, [r.get("title"), r.get("abstract")]))
        seeds_here = set(r.get("cited_seeds") or [])
        valid = set()
        for lab in seeds_here:
            rx = seed_require.get(lab)
            if rx and not any(x.search(text) for x in rx):
                dropped_by_seed_rule[lab] += 1
            else:
                valid.add(lab)
        if seeds_here and not valid:
            dropped_no_valid_seed += 1
            continue
        r["cited_seeds"] = sorted(valid, key=lambda x: int(x[1:]))
        r["cites_seed"] = bool(r["cited_seeds"])
        r.setdefault("first_seen_week", week)
        fresh.append(r)
    stats["seed_rule_removed_link"] = dropped_by_seed_rule
    stats["dropped_by_seed_rule"] = dropped_no_valid_seed
    stats["already_seen"] = already_seen
    stats["excluded"] = excluded
    stats["require_cancer_and_microbe_terms"] = require_both
    stats["dropped_by_topic_filter"] = len(topic_dropped)
    stats["dropped_by_topic_filter_list"] = topic_dropped
    stats["new_candidates"] = len(fresh)

    # priority: more seeds cited > found in both sources > newest
    fresh.sort(key=lambda r: r.get("publication_date") or "", reverse=True)
    fresh.sort(key=lambda r: (-len(r["cited_seeds"]), len(r.get("sources", [])) < 2))

    cap = int(cfg.get("max_per_week", 50))
    kept, rest = fresh[:cap], fresh[cap:]

    max_weeks = int(cfg.get("backlog_max_weeks", 8))
    y, w = map(int, week.split("-W"))
    this_monday = dt.date.fromisocalendar(y, w, 1)

    def fresh_enough(r):
        try:
            fy, fw = map(int, r["first_seen_week"].split("-W"))
            return (this_monday - dt.date.fromisocalendar(fy, fw, 1)).days < max_weeks * 7
        except Exception:
            return True
    aged = [r for r in rest if fresh_enough(r)]
    new_backlog = aged[:int(cfg.get("backlog_max_size", 200))]
    stats["kept"] = len(kept)
    stats["carried_to_backlog"] = len(new_backlog)
    stats["not_carried"] = len(rest) - len(new_backlog)
    stats["kept_drug_match"] = sum(1 for r in kept if r.get("drug_match"))
    stats["kept_no_cancer_term"] = sum(1 for r in kept if not r.get("has_cancer_term"))
    stats["kept_no_microbe_term"] = sum(1 for r in kept if not r.get("has_microbe_term"))

    public_fields = ("title", "authors", "venue", "publication_date", "doi", "s2_paper_id",
                     "openalex_id", "abstract", "url", "sources", "cited_seeds", "cites_seed",
                     "matched_terms", "has_microbe_term", "has_cancer_term",
                     "drug_match", "lens1_candidate", "other_dois", "first_seen_week")

    def clean(r):
        return {f: r.get(f) for f in public_fields}

    for r in kept:
        for k in alt_keys(r):
            seen[k] = week

    out = {
        "lens": cfg.get("lens"),
        "lens_name": cfg.get("name"),
        "week": week,
        "generated_at": now.isoformat(timespec="seconds"),
        "window": {"from": start.isoformat(), "to": today.isoformat()},
        "routes": stats["routes"],
        "seeds": [{"label": s.get("label"), "title": s["title"], "doi": s.get("doi"),
                   "s2_paper_id": s.get("s2_paper_id"), "openalex_id": s.get("openalex_id"),
                   "require_terms": s.get("require_terms")}
                  for s in cfg.get("seeds", [])],
        "drug_match_note": "drug_match lists Part 1 repurposed drugs (57) named in title/abstract; "
                           "lens1_candidate papers go to lens 1, lens 2 shows only a link.",
        "counts": stats,
        "attribution": "Data from Semantic Scholar (https://www.semanticscholar.org) and OpenAlex (https://openalex.org).",
        "papers": [clean(r) for r in kept],
    }
    save_json(weekly_path, out)
    save_json(SEEN_PATH, dict(sorted(seen.items())))
    save_json(BACKLOG_PATH, {"updated_week": week, "papers": [clean(r) for r in new_backlog]})

    print(json.dumps({"week": week, **stats}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
