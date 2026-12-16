from datetime import datetime
from zoneinfo import ZoneInfo
from agents import massy, simone, report_registry_v93_22 as registry
from modules import simone_report_integrity as integrity, report_workshop_v92 as workshop
from modules.report_content import extract_report_blocks
import pytest

ROME = ZoneInfo("Europe/Rome")
DATE = "2026-12-14"
EVENT = {"key": "jc", "event_name": "John Cena Classic", "aliases": ["John Cena Classic"], "promotion": "WWE", "status": "confirmed", "nights": [{"night_key": "jc_main", "date_local": DATE, "enabled": True}]}
CFG = {"events": [EVENT]}
TITLE = "WWE John Cena Classic RAW Results, Highlights and Key Moments for December 14, 2026"
def source(name, title=TITLE):
    return {"source": name, "title": title, "url": f"https://www.{name}.com/wwe-john-cena-classic-raw-results-december-14-2026", "published": "2026-12-14T23:31:00Z"}

def test_dual_brand_source_is_special_and_raw_context_is_not(monkeypatch):
    item = source("ringsidenews")
    match, reason = integrity.dynamic_special_event_match(item, CFG)
    assert match["event_key"] == "jc"
    assert simone.candidate_matches_special_report(item, {"aliases": match["aliases"], "date": DATE})[0]
    assert massy.report_hint(item, CFG)[0] == "John Cena Classic"
    wv = {**source("wrestleview"), "title": "WWE Raw Results ? 12/14/26 (John Cena Classic, 2nd Raw of the day)", "url": "https://www.wrestleview.com/wwe-raw-results/live-wwe-raw-results-december-14-2026-kissimmee"}
    assert integrity.dynamic_special_event_match(wv, CFG)[0]["event_key"] == "jc"
    contextual = {**item, "title": "WWE RAW Results December 14, 2026 - Before John Cena Classic", "url": "https://www.ringsidenews.com/wwe-raw-results-december-14-2026"}
    assert integrity.dynamic_special_event_match(contextual, CFG)[0] is None
    monkeypatch.setattr(registry, "load_special_events", lambda: [EVENT])
    entry = registry.build_registry_entry({"kind": "report", "source_title": TITLE, "source_url": item["url"], "title": TITLE}, wp_post_id=17056)
    assert entry["report_key"] == "special_event_jc_main_2026_12_14"

def test_third_source_is_deadline_bound_and_not_a_quick_report():
    rs, wv, wi = [source(n) for n in ("ringsidenews", "wrestleview", "wrestlinginc")]
    before = datetime(2026,12,15,8,29,tzinfo=ROME)
    after = before.replace(minute=30)
    assert integrity.choose_report_source([wi], DATE, before) is None
    assert integrity.choose_report_source([wi], DATE, after) is wi
    assert integrity.choose_report_source([wi,wv], DATE, after) is wv
    assert integrity.choose_report_source([wi,wv,rs], DATE, after) is rs
    assert integrity.is_canonical_report_source(wi)
    assert not integrity.is_canonical_report_source({**wi, "title": "WWE RAW Quick Results 12/14/26"})
    assert not integrity.candidate_date_evidence({**wi, "title": "WWE Raw Results 12/13/26"}, DATE)["matches"]

def test_wrestlinginc_extraction_preserves_real_live_entry_boundaries(monkeypatch):
    html = """<article class="news-post"><div class="news-article"><div class="columns-holder"><p>Intro paragraph.</p></div></div><div class="news-article"><section class="live-blog ended"><ul><li class="live-entry"><div class="live-article"><div class="live-header">8:00 PM</div><div class="live-section"><h3>First match</h3><p>First paragraph.</p><blockquote class="twitter-tweet"><p>Social caption</p><a href="https://x.com/WWE/status/123">post</a></blockquote><p>Second paragraph.</p><img src="https://www.wrestlinginc.com/img/gallery/match.jpg" alt="match"></div></div></li><li class="live-entry"><div class="live-section"><p>Final paragraph.</p></div></li></ul></section></div></article>"""
    url = source("wrestlinginc")["url"]
    blocks = extract_report_blocks(html, url)
    assert [b["type"] for b in blocks] == ["paragraph","heading","paragraph","embed","paragraph","image","paragraph"]
    monkeypatch.setattr(workshop, "upload_media", lambda url: (1,url))
    rendered = workshop.render_blocks(blocks, {i:b["text"] for i,b in enumerate(blocks) if "text" in b}, job={})
    markers = ["Intro paragraph.", "First match", "First paragraph.", "twitter.com/WWE/status/123", "Second paragraph.", "match.jpg", "Final paragraph."]
    assert [rendered.index(m) for m in markers] == sorted(rendered.index(m) for m in markers)
    with pytest.raises(ValueError, match="not ended"):
        extract_report_blocks(html.replace("live-blog ended", "live-blog"), url)


def test_real_cena_manual_record_with_stale_effective_registry(monkeypatch, tmp_path):
    stale = tmp_path / "effective.json"
    stale.write_text('{"events":[{"key":"unrelated","status":"confirmed"}]}')
    monkeypatch.setattr(registry, "EFFECTIVE_SPECIAL_EVENTS_FILE", stale)
    entry = registry.build_registry_entry({
        "kind":"report", "source":"ringsidenews", "source_title":TITLE,
        "source_url":"https://www.ringsidenews.com/wwe-john-cena-classic-raw-results-highlights-key-moments-december-14-2026/",
        "title":"WWE John Cena Classic del 14 dicembre 2026 - risultati e momenti salienti",
        "date":"2026-12-15",
    }, wp_post_id=17056)
    assert entry["report_key"] == "special_event_wwe_john_cena_classic_2026_main_2026_12_14"
    assert simone.report_already_published(entry, {}, {"items":[entry]}, [])
    assert not simone.report_already_published({"report_key":"wwe_raw_2026_12_14"}, {}, {"items":[entry]}, [])
