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
    ("航空券", r"航空券|航空|エア|フライト|国内線|国際線|JAL|ANA|ピーチ|Peach|ジェットスター|スカイマーク|ZIPAIR|LCC|就航|片道|往復|〜.{1,6}線"),
    ("鉄道", r"新幹線|JR|鉄道|列車|きっぷ|切符|フリーパス|周遊パス"),
    ("ツアー", r"ツアー|パッケージ|ダイナミックパッケージ|旅行代金"),
    ("宿・ホテル", r"ホテル|旅館|宿泊|宿|温泉|リゾート"),
    ("旅行支援・割引", r"旅行支援|割引|クーポン|ポイント|還元|補助"),
]
# Headlines must be about travel at all (a convenience-store sale is not).
TRAVEL_WORDS = re.compile(r"旅行|旅|ツアー|航空|エア|フライト|国内線|国際線|就航|空港|宿泊|宿|ホテル|旅館|温泉|リゾート|新幹線|JR|鉄道|観光|トラベル|ツーリスト|チェックイン|チェックアウト|応援割|旅行支援|JAL|ANA|LCC|クルーズ|グランピング", re.I)
DEAL_WORDS = re.compile(r"キャンペーン|セール|SALE|割引|割|特典|クーポン|OFF|オフ|円引|半額|還元|旅行支援|記念|限定|プレゼント|お得", re.I)


def search_url(query, days):
    params = {"q": f"{query} when:{days}d", "hl": "ja", "gl": "JP", "ceid": "JP:ja"}
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)


def place_in(place, title):
    """A katakana place name must stand alone (タイ is not the タイ in タイムセール); others just appear."""
    if re.fullmatch(r"[ァ-ヶー]+", place):
        return re.search(rf"(?<![ァ-ヶー]){re.escape(place)}(?![ァ-ヶー])", title) is not None
    return place in title


OVERSEAS = re.compile(r"国際線|海外|ローミング|ビザ|入国|カタール|エミレーツ|大韓|アシアナ|チャイナ|キャセイ|シンガポール航空|タイ国際|ベトナム航空|ユナイテッド|デルタ|ルフトハンザ|フィンエアー|タイガーエア|チェジュ|ジンエアー|スクート|セブ")
DOMESTIC = re.compile(r"国内線|国内旅行|国内ツアー|新幹線|JR|旅行支援|応援割|ふっこう割|都道府県|県民割")


def area_of(title, default, places_jp, places_abroad):
    """国内 or 海外 from the headline itself; the search's own area when the headline does not say."""
    abroad = OVERSEAS.search(title) or any(place_in(p, title) for p in places_abroad)
    home = DOMESTIC.search(title) or any(place_in(p, title) for p in places_jp)
    if abroad and not home:
        return "海外"
    if home and not abroad:
        return "国内"
    if abroad and home:  # e.g. 成田〜台中線: a route from Japan abroad is an overseas trip
        return "海外" if any(place_in(p, title) for p in places_abroad) or re.search("国際線", title) else "国内"
    return default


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
    places_jp = config.get("places_domestic", [])
    places_abroad = config.get("places_overseas", [])
    places = places_jp + places_abroad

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
            if any(w in title.lower() for w in skip) or not DEAL_WORDS.search(title) or not TRAVEL_WORDS.search(title):
                continue
            art_id = hashlib.sha1(e["link"].encode()).hexdigest()[:16]
            prev = items.get(art_id, {})
            items[art_id] = {
                "id": art_id,
                "title": title,
                "link": e["link"],
                "outlet": e["outlet"],
                "search_area": search["area"],
                "area": area_of(title, search["area"], places_jp, places_abroad),
                "kind": kind_of(title),
                "places": [p for p in places if place_in(p, title)],
                "published": iso(e["published"] or now),
                "first_seen": prev.get("first_seen", iso(now)),
            }

    # Re-judge everything kept from earlier runs too, so a rule change applies to stored campaigns at once.
    for art_id, it in list(items.items()):
        title = it["title"]
        if any(w in title.lower() for w in skip) or not DEAL_WORDS.search(title) or not TRAVEL_WORDS.search(title):
            del items[art_id]
            continue
        it["kind"] = kind_of(title)
        it["places"] = [p for p in places if place_in(p, title)]
        it["area"] = area_of(title, it.get("search_area", it["area"]), places_jp, places_abroad)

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
