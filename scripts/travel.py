"""Collect travel deals from Google News searches: domestic flight sales, and campaigns for chosen overseas destinations.

Run from the repository root:  python scripts/travel.py
Searches and destinations are set in config.toml under [travel]. Results go to docs/data/travel.json,
kept for keep_days. Stored items are judged again on every run, so a rule change applies to them at once.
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
    ("航空券", r"航空券|航空|エア|フライト|国内線|国際線|JAL|ANA|ピーチ|Peach|ジェットスター|スカイマーク|ZIPAIR|LCC|就航|片道|往復|〜.{1,6}線"),
    ("ツアー", r"ツアー|パッケージ|旅行代金"),
    ("ホテル", r"ホテル|リゾート|宿泊"),
]
# An overseas headline must be about the trip itself (flights, tours, hotels), not a Hawaii-themed shop in Tokyo.
TRIP_WORDS = re.compile(r"旅行|ツアー|航空|エア|フライト|就航|空港|直行便|便|線|ホテル|リゾート|宿泊|観光|クルーズ|トラベル|パッケージ|渡航", re.I)
DEAL_WORDS = re.compile(r"キャンペーン|セール|SALE|割引|割|特典|クーポン|OFF|オフ|円引|半額|還元|記念|限定|プレゼント|お得", re.I)
# A domestic flight: a domestic-route word, and nothing that points abroad.
DOMESTIC_FLIGHT = re.compile(r"国内線|国内航空券|羽田|伊丹|新千歳|那覇|福岡|鹿児島|仙台|小松|神戸|関西|中部|成田〜(札幌|福岡|那覇)|スカイマーク|ソラシド|エア・?ドゥ|スターフライヤー|フジドリーム|ピーチ|ジェットスター|JAL|ANA")
ABROAD = ["国際線", "海外", "ハワイ", "グアム", "台湾", "台北", "韓国", "ソウル", "中国", "上海", "香港", "タイ", "ベトナム", "シンガポール", "ヨーロッパ", "欧州", "アメリカ", "米国"]
# Places outside the chosen destinations: a headline about one of these is not about our destinations
# even if it says パリ気分 or the like.
ELSEWHERE = ["台湾", "台北", "韓国", "ソウル", "中国", "上海", "香港", "タイ", "バンコク", "ベトナム", "シンガポール", "フィリピン", "セブ", "バリ"]
# Domestic flights need a real price deal, not a sticker giveaway.
FLIGHT_DEAL = re.compile(r"セール|SALE|運賃|割引|割|OFF|オフ|円", re.I)


AIRLINES = ["ANA", "JAL", "ピーチ", "Peach", "ジェットスター", "スカイマーク", "ソラシド", "エア・ドゥ", "エアドゥ", "スターフライヤー", "フジドリーム", "ZIPAIR"]


def airline_of(title):
    return next((a for a in AIRLINES if a.lower() in title.lower()), None)


def search_url(query, days):
    params = {"q": f"{query} when:{days}d", "hl": "ja", "gl": "JP", "ceid": "JP:ja"}
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)


def word_in(word, title):
    """A katakana word must stand alone (パリ is not the パリ in パリッと); others just appear."""
    if re.fullmatch(r"[ァ-ヶー・]+", word):
        return re.search(rf"(?<![ァ-ヶー]){re.escape(word)}(?![ァ-ヶー])", title) is not None
    return word in title


def destination_of(title, destinations):
    for d in destinations:
        if any(word_in(w, title) for w in d["words"]):
            return d["name"]
    return None


def kind_of(title):
    for name, pattern in KINDS:
        if re.search(pattern, title, re.I):
            return name
    return "その他"


def judge(title, skip, destinations):
    """("海外", destination) / ("国内", None) for a deal worth showing, or None to leave it out."""
    if any(w in title.lower() for w in skip) or not DEAL_WORDS.search(title):
        return None
    dest = destination_of(title, destinations)
    if dest:
        if any(word_in(w, title) for w in ELSEWHERE) or not TRIP_WORDS.search(title):
            return None
        return "海外", dest
    if (kind_of(title) == "航空券" and DOMESTIC_FLIGHT.search(title) and FLIGHT_DEAL.search(title)
            and not any(word_in(w, title) for w in ABROAD)):
        return "国内", None
    return None


def main():
    config = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("travel", {})
    if not config.get("searches"):
        print("travel: no searches configured")
        return
    now = datetime.now(timezone.utc)
    keep = timedelta(days=config.get("keep_days", 30))
    skip = [w.lower() for w in config.get("skip_words", [])]
    destinations = config.get("destinations", [])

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
            art_id = hashlib.sha1(e["link"].encode()).hexdigest()[:16]
            prev = items.get(art_id, {})
            items[art_id] = {
                "id": art_id,
                "title": e["title"],
                "link": e["link"],
                "outlet": e["outlet"],
                "published": iso(e["published"] or now),
                "first_seen": prev.get("first_seen", iso(now)),
            }

    # Judge every item, new or stored: keep only domestic flights and the chosen destinations.
    for art_id, it in list(items.items()):
        verdict = judge(it["title"], skip, destinations)
        if not verdict:
            del items[art_id]
            continue
        it["area"], it["dest"] = verdict
        it["kind"] = kind_of(it["title"])
        for stale in ("places", "search_area"):
            it.pop(stale, None)

    # Drop old ones, then near-duplicates (the same deal reported by several outlets), keeping the earliest.
    fresh = [it for it in items.values() if parse_iso(it["published"]) >= now - keep]
    fresh.sort(key=lambda it: it["published"])
    kept, keys, sales = [], [], {}
    for it in fresh:
        key = bigrams(it["title"])
        if any(key and k and len(key & k) / min(len(key), len(k)) >= 0.6 for k in keys):
            continue
        # One domestic sale per airline per week: outlets word the same ANA タイムセール many ways.
        airline = it["area"] == "国内" and airline_of(it["title"])
        if airline:
            when = parse_iso(it["published"])
            if any(abs((when - t).days) < 7 for t in sales.get(airline, [])):
                continue
            sales.setdefault(airline, []).append(when)
        keys.append(key)
        kept.append(it)
    kept.sort(key=lambda it: it["published"], reverse=True)

    data = {
        "generated_at": iso(now),
        "since": old.get("since", iso(now)),
        "destinations": [d["name"] for d in destinations],
        "searches": statuses,
        "items": kept,
    }
    OUT_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {}
    for it in kept:
        label = it["dest"] or "国内航空券"
        counts[label] = counts.get(label, 0) + 1
    print(f"travel: {len(kept)} deals {counts}; {sum(1 for s in statuses if s['ok'])}/{len(statuses)} searches ok")


if __name__ == "__main__":
    main()
