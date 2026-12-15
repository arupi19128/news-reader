"""Collect travel campaigns and sales (domestic and overseas) from Google News searches.

Run from the repository root:  python scripts/travel.py
Searches are set in config.toml under [travel]. Results go to docs/data/travel.json and are kept for keep_days.
"""

import hashlib
import json
import re
import sys
import tomllib
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_news import bigrams, fetch, iso, parse_feed, parse_iso  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.toml"
OUT_PATH = ROOT / "docs" / "data" / "travel.json"

# What kind of deal it is, judged from the headline (first match wins).
KINDS = [
    ("航空券", r"航空券|航空|フライト|国内線|国際線|JAL|ANA|ピーチ|Peach|ジェットスター|スカイマーク|ZIPAIR|LCC|運賃|就航"),
    ("鉄道", r"新幹線|JR|鉄道|列車|きっぷ|切符|パス"),
    ("ツアー", r"ツアー|パッケージ|ダイナミックパッケージ|旅行代金"),
    ("宿・ホテル", r"ホテル|旅館|宿泊|宿|温泉|リゾート"),
    ("旅行支援・割引", r"旅行支援|割引|クーポン|ポイント|還元|補助"),
]
DEAL_WORDS = re.compile(r"キャンペーン|セール|SALE|割引|割|特典|クーポン|OFF|オフ|円引|半額|還元|旅行支援|記念|限定|プレゼント|お得", re.I)


def search_url(query, days):
    params = {"q": f"{query} when:{days}d", "hl": "ja", "gl": "JP", "ceid": "JP:ja"}
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)


def place_in(place, title):
    """A katakana place name must stand alone (タイ is not the タイ in タイムセール); others just appear."""
    if re.fullmatch(r"[ァ-ヶー]+", place):
        return re.search(rf"(?<![ァ-ヶー]){re.escape(place)}(?![ァ-ヶー])", title) is not None
    return place in title


def kind_of(title):
    for name, pattern in KINDS:
        if re.search(pattern, title, re.I):
            return name
    return "その他"


def main():
    config = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("travel", {})
    if not config.get("searches"):
        print("travel: no searches configured")
        return
    now = datetime.now(timezone.utc)
    keep = timedelta(days=config.get("keep_days", 30))
    skip = [w.lower() for w in config.get("skip_words", [])]
    places = config.get("places", [])

    old = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.exists() else {}
    items = {it["id"]: it for it in old.get("items", [])}
    statuses = []

    for search in config["searches"]:
        try:
            entries = parse_feed(fetch(search_url(search["query"], config.get("days", 7))),
                                 {"name": "Googleニュース", "google_news": search["query"]})
        except Exception as e:  # one failed search must not stop the others
            statuses.append({"query": search["query"], "ok": False, "error": str(e)[:160]})
            continue
        statuses.append({"query": search["query"], "ok": True, "count": len(entries)})
        for e in entries:
            title = e["title"]
            if any(w in title.lower() for w in skip) or not DEAL_WORDS.search(title):
                continue
            art_id = hashlib.sha1(e["link"].encode()).hexdigest()[:16]
            prev = items.get(art_id, {})
            items[art_id] = {
                "id": art_id,
                "title": title,
                "link": e["link"],
                "outlet": e["outlet"],
                "area": search["area"],
                "kind": kind_of(title),
                "places": [p for p in places if place_in(p, title)],
                "published": iso(e["published"] or now),
                "first_seen": prev.get("first_seen", iso(now)),
            }

    # Drop old ones, then near-duplicates (the same campaign reported by several outlets), keeping the earliest.
    fresh = [it for it in items.values() if parse_iso(it["published"]) >= now - keep]
    fresh.sort(key=lambda it: it["published"])
    kept, keys = [], []
    for it in fresh:
        key = bigrams(it["title"])
        if any(key and k and len(key & k) / min(len(key), len(k)) >= 0.6 for k in keys):
            continue
        keys.append(key)
        kept.append(it)
    kept.sort(key=lambda it: it["published"], reverse=True)

    data = {
        "generated_at": iso(now),
        "since": old.get("since", iso(now)),
        "searches": statuses,
        "items": kept,
    }
    OUT_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {a: sum(1 for it in kept if it["area"] == a) for a in ("国内", "海外")}
    print(f"travel: {len(kept)} campaigns ({counts}); {sum(1 for s in statuses if s['ok'])}/{len(statuses)} searches ok")


if __name__ == "__main__":
    main()
