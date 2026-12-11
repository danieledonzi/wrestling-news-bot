from __future__ import annotations

import base64
import html
import json
import os
import re
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.translation_validation import excerpt_translation_evidence, language_escape_evidence

from agents.gemini_ledger import make_operation_id, record_gemini_attempt, record_gemini_event
from urllib.parse import urljoin, urlparse

import requests
from agents import source_body
from bs4 import BeautifulSoup, Tag

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / "state"
NEWSROOM_STATE_DIR = STATE_DIR / "newsroom"
ARTIFACT_DIR = ROOT / "artifacts" / "newsroom"

MENZO_DECISIONS_FILE = NEWSROOM_STATE_DIR / "menzo_decisions_latest.json"
BOB_ARTICLES_FILE = NEWSROOM_STATE_DIR / "bob_articles_latest.json"
SIMONE_REPORT_STATUS_FILE = NEWSROOM_STATE_DIR / "simone_report_publish_latest.json"
ARTIFACT_BOB_FILE = ARTIFACT_DIR / "bob_articles.json"

BOB_VERSION = "v95_4_gemini_purpose_based_model_routing"
REQUEST_TIMEOUT = int(os.getenv("V93_BOB_REQUEST_TIMEOUT", "18"))
MAX_ARTICLES_PER_RUN = int(os.getenv("V93_BOB_MAX_ARTICLES_PER_RUN", "5"))
MAX_ARTICLES_WITH_REPORT = int(os.getenv("V93_BOB_MAX_ARTICLES_WITH_REPORT", "4"))
POST_SHOW_MAX_ARTICLES = int(os.getenv("V93_BOB_POST_SHOW_MAX_ARTICLES", "6"))
AUDIT_CHARS = int(os.getenv("V93_BOB_AUDIT_CHARS", "24000"))
DEFAULT_BOB_MODEL_CHAIN = "gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.5-flash,gemini-2.5-flash-lite,gemini-2.5-flash"
DEFAULT_BOB_PREMIUM_MODEL_CHAIN = "gemini-3.5-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-2.5-flash-lite,gemini-2.5-flash"
DEFAULT_BOB_STANDARD_MODEL_CHAIN = "gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-2.5-flash-lite,gemini-2.5-flash"
BOB_PREMIUM_MIN_SCORE = int(os.getenv("BOB_PREMIUM_MIN_SCORE", "85"))
BOB_PREMIUM_PRIORITY_LABELS = {x.strip().lower() for x in os.getenv("BOB_PREMIUM_PRIORITY_LABELS", "high").split(",") if x.strip()}
BOB_PREMIUM_ARTICLE_TYPES = {x.strip().lower() for x in os.getenv("BOB_PREMIUM_ARTICLE_TYPES", "hard_news,report_related,major_return,contract_roster,title_change,injury_major,ple_event").split(",") if x.strip()}
BOB_PREMIUM_CATEGORY_HINTS = {x.strip().lower() for x in os.getenv("BOB_PREMIUM_CATEGORY_HINTS", "WWE,AEW,NXT,TNA").split(",") if x.strip()}
BOB_TITLE_CHAIN_MODE = "same_as_body_translation"
BOB_GEMINI_MODEL_CHAIN_SET = "BOB_GEMINI_MODEL_CHAIN" in os.environ
GEMINI_MODEL_CHAIN_SET = "GEMINI_MODEL_CHAIN" in os.environ
LEGACY_BOB_MODEL_CHAIN_OVERRIDE = BOB_GEMINI_MODEL_CHAIN_SET or GEMINI_MODEL_CHAIN_SET
MODEL_CHAIN = [
    m.strip()
    for m in os.getenv("BOB_GEMINI_MODEL_CHAIN", os.getenv("GEMINI_MODEL_CHAIN", DEFAULT_BOB_MODEL_CHAIN)).split(",")
    if m.strip()
]
BOB_PREMIUM_MODEL_CHAIN = [m.strip() for m in os.getenv("BOB_PREMIUM_MODEL_CHAIN", DEFAULT_BOB_PREMIUM_MODEL_CHAIN).split(",") if m.strip()]
BOB_STANDARD_MODEL_CHAIN = [m.strip() for m in os.getenv("BOB_STANDARD_MODEL_CHAIN", DEFAULT_BOB_STANDARD_MODEL_CHAIN).split(",") if m.strip()]
BOB_TERMINAL_TAIL_MODEL = os.getenv("BOB_TERMINAL_TAIL_MODEL", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite"
TERMINAL_TAIL_WINDOW = 5

ARTICLE_SELECTORS = ["article", "main article", ".article-body", ".post-content", ".entry-content", ".content", "main"]
TRANSLATABLE_TYPES = {"text", "heading", "quote"}
EMBED_DOMAINS = ["x.com", "twitter.com", "instagram.com", "youtube.com", "youtube-nocookie.com", "youtu.be", "tiktok.com", "threads.net", "facebook.com", "bsky.app"]

BIO_PATTERNS = [
    re.compile(r"\babout\s+the\s+author\b", re.I),
    re.compile(r"\bfounder\s+of\s+ringside\s+news\b", re.I),
    re.compile(r"\bfelix\s+upton\b.*\bringside\s+news\b", re.I),
    re.compile(r"\bsteve\s+carrier\b.*\bringside\s+news\b", re.I),
    re.compile(r"^\s*(?:(?:for\s+(?:more|the\s+latest)\s+(?:news|updates)[,:]?\s+)|(?:please\s+))?(?:you\s+can\s+)?follow\s+.+\s+on\s+(twitter|x|instagram|facebook|bluesky)\b", re.I),
    re.compile(r"\bhas\s+(over\s+)?\d+\s+years\s+of\s+experience\b", re.I),
    re.compile(r"\bhas\s+been\s+(reporting\s+on|covering)\s+(pro\s+)?wrestling\b", re.I),
    re.compile(r"\bhis\s+(stories|work)\s+(have\s+been\s+featured|at|on)\b", re.I),
    re.compile(r"\bher\s+(stories|work)\s+(have\s+been\s+featured|at|on)\b", re.I),
    re.compile(r"\b(tmz|forbes|bleacher\s+report)\b.*\b(ringside\s+news|featured)\b", re.I),
    re.compile(r"\bdelivering\s+trusted\s+news\s+and\s+backstage\s+updates\b", re.I),
    re.compile(r"\b(more|read more)\s+from\s+[A-Z][a-z]+", re.I),
    re.compile(r"\bthanks\s+to\s+.+\s+for\s+the\s+transcription\b", re.I),
    re.compile(r"\bplease\s+credit\b", re.I),
    re.compile(r"\bh/?t\s+to\b", re.I),
    re.compile(r"\bfor\s+the\s+transcription\b", re.I),
    re.compile(r"\bwe\s+at\s+wrestling\s+inc\.?\s+wish\b", re.I),
]
CTA_PATTERNS = [
    re.compile(r"\bconnect\s+with\s+us\s+on\s+(bluesky|twitter|x|facebook|instagram)\b", re.I),
    re.compile(r"\badd\s+as\s+a\s+preferred\s+source\s+on\s+google\b", re.I),
    re.compile(r"\bsound\s+off\s+in\s+the\s+comments\b", re.I),
    re.compile(r"\b(let\s+us\s+know|share\s+your\s+thoughts|please\s+share\s+your\s+thoughts)\b", re.I),
    re.compile(r"^\s*what\s+do\s+you\s+think\b", re.I),
    re.compile(r"\bso\s+it\s+remains\s+to\s+be\s+seen\b", re.I),
    re.compile(r"\bstay\s+tuned\b", re.I),
    re.compile(r"\bsubscribe\b|\bclick\s+here\b|^\s*(?:sign\s+up|join)\b.{0,80}\bnewsletter\b", re.I),
    re.compile(r"^\s*(?:(?:get|receive|read)\s+(?:our|the\s+free)\s+(?:free\s+)?newsletter\b|don['’]t\s+miss\s+(?:the\s+)?updates\b.{0,60}\bour\s+newsletter\b)", re.I),
]
SOURCE_SELF_REFERENCE_SITE_RE = r"(?:ringside\s+news|wrestling\s*inc\.?|fightful|pwinsider|f4wonline|wrestling\s+observer|sescoops|ewrestlingnews|411mania|bodyslam\.net)"
SOURCE_TERMINAL_BOILERPLATE_PATTERNS = [
    re.compile(
        r"(?=.*\btranscript(?:ion)?\b)"
        rf"(?=.*(?:\b(?:produced|prepared)(?:\s+\w+){{0,3}}\s+exclusively\s+(?:for|by)\s+{SOURCE_SELF_REFERENCE_SITE_RE}\b"
        rf"|\b(?:produced|prepared)(?:\s+\w+){{0,3}}\s+exclusively\s+from.{{0,40}}\b{SOURCE_SELF_REFERENCE_SITE_RE}\b.{{0,20}}\b(?:recording|audio|video)\b"
        rf"|\bwe\s+at\s+{SOURCE_SELF_REFERENCE_SITE_RE}\b.{{0,80}}\b(?:produced|prepared)(?:\s+\w+){{0,3}}\s+exclusively\b))"
        r"(?=.*\b(?:credit|attribution)\b)(?=.*\bexcerpts?\b)",
        re.I,
    ),
    re.compile(
        rf"(?=.*\b{SOURCE_SELF_REFERENCE_SITE_RE}\b)"
        r"(?=.*\bhas\s+(?:been\s+)?(?:breaking|covering|covered|reporting)\b.{0,40}\b(?:wrestling|news)\b)"
        r"(?=.*\b(?:his|her)\s+(?:reports?|reporting|work|stories|articles)\b.{0,10}\b(?:(?:has|have)\s+been\s+featured\s+(?:by|in|on)|featured\s+(?:by|in|on)|(?:has|have)\s+appeared\s+(?:in|on)|published\s+(?:by|in|on)|picked\s+up\s+by)\b)",
        re.I,
    ),
]
FOOTER_START_PATTERNS = [
    re.compile(r"\babout\s+the\s+author\b", re.I),
    re.compile(r"\bfounder\s+of\s+ringside\s+news\b", re.I),
    re.compile(r"\badd\s+as\s+a\s+preferred\s+source\s+on\s+google\b", re.I),
    re.compile(r"\bhas\s+(over\s+)?\d+\s+years\s+of\s+experience\b", re.I),
    re.compile(r"\bhas\s+been\s+(reporting\s+on|covering)\s+(pro\s+)?wrestling\b", re.I),
    re.compile(r"\bhis\s+(stories|work)\s+(have\s+been\s+featured|at|on)\b", re.I),
    # A standalone navigation label, never an editorial mention of the spotlight.
    re.compile(r"^\s*spotlight\b(?:\s*:\s*|\s+)?(?:(?:wwe|aew|nxt|tna|roh)\b\s*)?(?:(?:videos|news)\b)?\s*:?\s*$", re.I),
    re.compile(r"\brelated\s+(articles|posts|news)\b", re.I),
    re.compile(r"\bmore\s+(wwe|aew|nxt|tna|roh)\s+news\b", re.I),
]
SOURCE_INTRO_PATTERNS = [re.compile(r"^\s*according\s+to\s+.+?:\s*$", re.I), re.compile(r"^\s*per\s+.+?:\s*$", re.I)]
SOURCE_SELF_REFERENCE_PATTERNS = [
    re.compile(rf"\b{SOURCE_SELF_REFERENCE_SITE_RE}\s+(?:will\s+)?(?:continue|continuerà|continueranno)\s+(?:(?:to|a)\s+)?(?:monitor|follow|cover|provide|seguire|monitorare|fornire)\b", re.I),
    re.compile(rf"\bstay\s+tuned\s+(?:to\s+)?{SOURCE_SELF_REFERENCE_SITE_RE}\b", re.I),
    re.compile(rf"\bwe\s+at\s+{SOURCE_SELF_REFERENCE_SITE_RE}\b", re.I),
    re.compile(rf"\b{SOURCE_SELF_REFERENCE_SITE_RE}\s+(?:will\s+)?bring\s+you\s+(?:more\s+)?updates\b", re.I),
    re.compile(rf"\b{SOURCE_SELF_REFERENCE_SITE_RE}\s+will\s+(?:have|provide)\s+(?:full|live|match-by-match)\b[^.!?]{{0,100}}\b(?:coverage|updates|details)\b", re.I),
]


def _int_or_none(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except Exception:
        return None


def bob_model_routing(item: dict[str, Any]) -> dict[str, Any]:
    score = _int_or_none(item.get("score") if item.get("score") is not None else item.get("menzo_score"))
    priority_label = str(item.get("priority_label") or item.get("ai_priority_label") or item.get("priority") or "").strip().lower()
    article_type = str(item.get("article_type") or "").strip().lower()
    category_hint = str(item.get("category_hint") or "").strip().lower()
    if LEGACY_BOB_MODEL_CHAIN_OVERRIDE:
        reason = "BOB_GEMINI_MODEL_CHAIN explicitly set" if BOB_GEMINI_MODEL_CHAIN_SET else "GEMINI_MODEL_CHAIN explicitly set"
        return {"kind": "legacy_override", "chain": MODEL_CHAIN, "reason": reason, "native_score": score, "priority_label": priority_label, "article_type": article_type, "category_hint": category_hint}
    director = item.get("editorial_director") if isinstance(item.get("editorial_director"), dict) else {}
    if (item.get("decision_authority") == "editorial_director" and
            director.get("editorial_class") == "MUST_PUBLISH" and
            director.get("recommended_action") == "SELECT"):
        return {"kind": "premium", "chain": BOB_PREMIUM_MODEL_CHAIN,
                "reason": "editorial_director_must_publish", "native_score": score,
                "priority_label": priority_label, "article_type": article_type,
                "category_hint": category_hint}
    if score is not None and score >= BOB_PREMIUM_MIN_SCORE:
        return {"kind": "premium", "chain": BOB_PREMIUM_MODEL_CHAIN, "reason": f"score>={BOB_PREMIUM_MIN_SCORE}", "native_score": score, "priority_label": priority_label, "article_type": article_type, "category_hint": category_hint}
    if priority_label in BOB_PREMIUM_PRIORITY_LABELS and article_type in BOB_PREMIUM_ARTICLE_TYPES:
        reason = "priority_label+important_article_type"
        if category_hint in BOB_PREMIUM_CATEGORY_HINTS:
            reason += "+category_hint"
        return {"kind": "premium", "chain": BOB_PREMIUM_MODEL_CHAIN, "reason": reason, "native_score": score, "priority_label": priority_label, "article_type": article_type, "category_hint": category_hint}
    return {"kind": "standard", "chain": BOB_STANDARD_MODEL_CHAIN, "reason": "conservative_cost_default", "native_score": score, "priority_label": priority_label, "article_type": article_type, "category_hint": category_hint}

def is_source_self_reference_text(text: str) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    return any(pattern.search(cleaned) for pattern in SOURCE_SELF_REFERENCE_PATTERNS)


def strip_source_promotional_sentences(text: str) -> str:
    """Preserve facts sharing a paragraph with an identifiable source CTA."""
    for pattern in SOURCE_SELF_REFERENCE_PATTERNS:
        for match in reversed(list(pattern.finditer(text))):
            prefix = text[:match.start()].rstrip()
            if prefix and not re.search(r"[.!?][\"”’')]*$", prefix):
                continue  # Do not infer a new sentence inside an editorial clause.
            end = re.search(r"[.!?](?:[\"”’']?)(?=\s|$)", text[match.end():])
            boundary = match.end() + end.end() if end else len(text)
            text = clean_text(prefix + ' ' + text[boundary:])
    return text
QUOTE_RE = re.compile(r"[“\"]([^”\"]{60,})[”\"]")
EMBED_URL_RE = re.compile(r"https?://(?:www\.)?(?:x\.com|twitter\.com|instagram\.com|youtube\.com|youtube-nocookie\.com|youtu\.be|tiktok\.com|threads\.net|facebook\.com|bsky\.app)/[^\s\"'<>\\]+", re.I)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def clean_text(value: str) -> str:
    value = html.unescape(value or "")
    return re.sub(r"\s+", " ", value).strip()


def text_key(value: str) -> str:
    value = clean_text(value).lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def absolute_url(base: str, value: str) -> str:
    return urljoin(base, value or "").strip()


def fetch_html(url: str) -> str:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36", "Accept-Language": "en-US,en;q=0.9,it;q=0.8"}
    response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.text


def image_signature(url: str) -> str:
    parsed = urlparse(url or "")
    name = parsed.path.lower().replace("/wp-content/smush-avif/", "/wp-content/uploads/").rsplit("/", 1)[-1]
    name = re.sub(r"\.(avif|webp|jpg|jpeg|png)$", "", name)
    return re.sub(r"^l-", "", name)


def same_image(a: str, b: str) -> bool:
    if not a or not b:
        return False
    pa = urlparse(a)
    pb = urlparse(b)
    if (pa.netloc.lower(), pa.path.rstrip("/")) == (pb.netloc.lower(), pb.path.rstrip("/")):
        return True
    return bool(image_signature(a) and image_signature(a) == image_signature(b))


def extract_meta(soup: BeautifulSoup, url: str) -> dict[str, str]:
    def meta(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return clean_text(tag.get("content", "")) if tag else ""
    title = meta("og:title") or (clean_text(soup.title.get_text(" ")) if soup.title else "")
    image = meta("og:image")
    return {"source_title": title, "description": meta("og:description") or meta("description"), "featured_image": absolute_url(url, image) if image else ""}


def choose_article_root(soup: BeautifulSoup) -> Tag:
    for selector in ARTICLE_SELECTORS:
        found = soup.select_one(selector)
        if found and len(clean_text(found.get_text(" "))) > 500:
            return found
    return soup.body or soup


def structured_article_body(soup: BeautifulSoup) -> str:
    """Return the longest schema.org articleBody, never a description fallback."""
    bodies: list[str] = []
    def visit(value: Any) -> None:
        if isinstance(value, dict):
            kind = value.get("@type") or ""
            kinds = kind if isinstance(kind, list) else [kind]
            if any(str(x).lower() in {"article", "newsarticle", "blogposting"} for x in kinds):
                body = clean_text(str(value.get("articleBody") or ""))
                if len(body) >= 200:
                    bodies.append(body)
            for child in value.values(): visit(child)
        elif isinstance(value, list):
            for child in value: visit(child)
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        try: visit(json.loads(script.string or script.get_text(" ", strip=True) or "{}"))
        except Exception: continue
    return max(bodies, key=len, default="")


def article_coverage_root(root: Tag) -> Tag:
    """Recognize an explicit editorial body without changing media traversal."""
    if root and 'rsn-single-article' in (root.get('class') or []):
        bodies = root.select('.entry-content.rsn-single-content')
        if len(bodies) == 1:
            return bodies[0]
    return root


def assess_body_completeness(root: Tag, elements: list[dict[str, Any]], soup: BeautifulSoup) -> dict[str, Any]:
    root_text = clean_text(root.get_text(" ")) if root else ""
    # Use the same body for extracted editorial text and its coverage proof.
    # The OUTER root still owns all access-wall checks and media traversal.
    coverage_root = article_coverage_root(root)
    coverage_text = clean_text(coverage_root.get_text(" ")) if coverage_root else ""
    page_text = clean_text(soup.get_text(" "))
    extracted = clean_text(" ".join(str(e.get("text") or e.get("markdown") or "") for e in elements if e.get("type") in {"text", "heading", "quote", "table"}))
    structured = structured_article_body(soup)
    root_coverage = min(1.0, len(extracted) / max(1, len(coverage_text)))
    structured_coverage = min(1.0, len(extracted) / max(1, len(structured))) if structured else None
    extracted_terms=set(re.findall(r"[a-z0-9à-ÿ]{3,}",extracted.lower()))
    structured_terms=set(re.findall(r"[a-z0-9à-ÿ]{3,}",structured.lower()))
    structured_overlap = len(extracted_terms & structured_terms) / max(1,len(structured_terms)) if structured_terms else None
    marker_re = re.compile(r"\b(?:continue\s+reading\s+with\s+a\s+subscription|unlock\s+this\s+article|subscribe\s+to\s+unlock|become\s+a\s+member\s+to\s+read|access\s+the\s+full\s+article|this\s+article\s+is\s+for\s+subscribers|(?:subscribe|sign\s+in|log\s+in|register)\s+to\s+(?:continue|read)|already\s+a\s+subscriber|remaining\s+content|content\s+is\s+(?:only\s+)?for\s+(?:subscribers|members)|paywall)\b", re.I)
    root_markers = sorted(set(m.group(0).lower() for m in marker_re.finditer(root_text)))
    page_markers = sorted(set(m.group(0).lower() for m in marker_re.finditer(page_text)))
    wall_attr_re=re.compile(r"(?:^|[-_\s])(?:paywall|subscriber-only|locked-content|metered-content|premium-content)(?:$|[-_\s])",re.I)
    associated_dom_signals=[]; page_dom_signals=[]
    root_related=[]
    if root:
        root_related=[root,*list(root.parents),*list(root.find_all(True))]
        # Root descendants and ancestors are associated with the selected article.
        # Unrelated page chrome (sidebars/footers) is intentionally excluded here.
    for node in soup.find_all(attrs={"class":True})+soup.find_all(attrs={"id":True}):
        attrs=node_classes(node)
        if not wall_attr_re.search(attrs):
            continue
        page_dom_signals.append(attrs[:300])
        if node in root_related:
            associated_dom_signals.append(attrs[:300])
    wall_dom_signals=sorted(set(associated_dom_signals))
    page_only_dom_signals=sorted(set(page_dom_signals)-set(wall_dom_signals))
    page_wide_restriction=bool((page_markers and wall_dom_signals) or len(page_dom_signals)>=2)
    markers = root_markers or (page_markers if page_wide_restriction else [])
    root_is_document_fallback = getattr(root, "name", "") in {"body", "html", "[document]"}
    structured_verifies = bool(structured and structured_coverage is not None and structured_coverage >= 0.80 and structured_overlap is not None and structured_overlap >= 0.75)
    dom_verifies = bool(not root_is_document_fallback and root_coverage >= 0.55)
    complete = bool(len(extracted) >= 200 and not markers and not wall_dom_signals and (structured_verifies or dom_verifies))
    reasons=[]
    if len(extracted) < 200: reasons.append("insufficient_editorial_text")
    if markers or wall_dom_signals: reasons.append("truncation_or_access_marker")
    if root_is_document_fallback and not structured_verifies: reasons.append("unverified_document_root")
    if not structured_verifies and not dom_verifies: reasons.append("insufficient_extraction_coverage")
    return {
        "extraction_finished": True, "body_complete": complete,
        "body_complete_reason": "verified_structured_body" if structured_verifies and complete else "verified_dom_coverage" if complete else "body_incomplete",
        "body_incomplete_reasons": reasons, "root_text_chars": len(coverage_text), "extracted_text_chars": len(extracted),
        "article_container_text_chars": len(root_text),
        "coverage_root_name": getattr(coverage_root, "name", ""),
        "coverage_root_classes": node_classes(coverage_root)[:300] if coverage_root else "",
        "root_coverage_ratio": round(root_coverage, 4), "structured_article_body_chars": len(structured),
        "structured_coverage_ratio": round(structured_coverage, 4) if structured_coverage is not None else None,
        "structured_token_overlap_ratio": round(structured_overlap, 4) if structured_overlap is not None else None,
        "structured_article_body": structured if structured_verifies else "", "truncation_access_markers": markers,
        "access_wall_dom_signals":wall_dom_signals, "page_access_wall_markers":page_markers, "page_unassociated_access_wall_dom_signals":page_only_dom_signals,
        "selected_root_name": getattr(root, "name", ""), "selected_root_classes": node_classes(root)[:300] if root else "",
    }


def node_classes(node: Tag) -> str:
    vals: list[str] = []
    for attr in ["class", "id", "aria-label", "role"]:
        raw = node.get(attr, "")
        vals.extend(raw if isinstance(raw, list) else [str(raw)])
    return " ".join(str(v) for v in vals).lower()


def canonical_embed_url(url: str) -> str:
    from modules.meta_embeds import canonical_meta_url
    meta_url = canonical_meta_url(url)
    if meta_url:
        return meta_url
    url = html.unescape((url or "").replace("\\/", "/").strip())
    url = url.replace("https://twitter.com/", "https://x.com/").replace("http://twitter.com/", "https://x.com/")
    if "x.com/" in url or "twitter.com/" in url:
        url = re.sub(r"\?.*$", "", url)
    return url.rstrip("/")



def is_valid_x_status_url(url: str) -> bool:
    url = canonical_embed_url(url)
    parsed = urlparse(url)
    host = parsed.netloc.lower().replace("www.", "")
    path = parsed.path
    if host not in {"x.com", "twitter.com"}:
        return False
    if "intent/tweet" in url.lower() or "/intent/" in path.lower():
        return False
    return bool(re.fullmatch(r"/[^/?#]+/status/\d+", path.rstrip("/")))

def is_valid_editorial_embed_url(url: str) -> bool:
    url = canonical_embed_url(url)
    parsed = urlparse(url)
    host = parsed.netloc.lower().replace("www.", "")
    path = parsed.path.lower()
    query = parsed.query.lower()
    if not host or not path:
        return False
    if any(bad in url.lower() for bad in ["intent/tweet", "sharer.php", "share?", "/profile.php", "addthis", "mailto:"]):
        return False
    if host in {"x.com", "twitter.com"}:
        return is_valid_x_status_url(url)
    if host == "bsky.app":
        return "/post/" in path
    if host == "instagram.com":
        from modules.meta_embeds import canonical_meta_url
        return bool(canonical_meta_url(url))
    if host in {"youtube.com", "youtube-nocookie.com"}:
        return path.startswith(("/watch", "/embed/", "/shorts/")) and ("v=" in query or path.startswith(("/embed/", "/shorts/")))
    if host == "youtu.be":
        return len(path.strip("/")) > 4
    if host == "tiktok.com":
        return "/video/" in path
    if host == "threads.net":
        return "/post/" in path or "/t/" in path
    if host == "facebook.com":
        from modules.meta_embeds import canonical_meta_url
        return bool(canonical_meta_url(url))
    return False


def is_cta_text(text: str) -> bool:
    return any(p.search(text or "") for p in CTA_PATTERNS)


def is_footer_start_text(text: str) -> bool:
    return any(p.search(text or "") for p in FOOTER_START_PATTERNS)


def is_high_confidence_source_terminal_boilerplate(text: str) -> bool:
    return any(p.search(text or "") for p in SOURCE_TERMINAL_BOILERPLATE_PATTERNS)


def is_terminal_source_boilerplate_position(elements: list[dict[str, Any]], index: int) -> bool:
    for item in elements[index + 1:]:
        kind = item.get("type")
        text = clean_text(item.get("text", "")) if kind in {"text", "heading", "quote"} else ""
        if text and (is_high_confidence_source_terminal_boilerplate(text)
                     or any(p.search(text) for p in BIO_PATTERNS)
                     or is_footer_start_text(text)
                     or is_cta_text(text)):
            continue
        return False
    return True


def is_bio_or_footer_text(text: str) -> bool:
    text = clean_text(text)
    if not text or len(text) < 20:
        return True
    return is_cta_text(text) or any(p.search(text) for p in BIO_PATTERNS)


def is_probable_long_quote(text: str) -> bool:
    text = clean_text(text)
    return len(text) >= 90 and (text.startswith(("\"", "“", "'")) or bool(QUOTE_RE.search(text)))


def decode_possible_rsn_lazy_embed_html(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def pick_srcset_url(value: str) -> str:
    raw = html.unescape(str(value or "").replace("\\/", "/")).strip()
    if not raw:
        return ""
    best_url = ""
    best_width = -1
    for part in raw.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        url = bits[0].strip()
        width = 0
        if len(bits) > 1:
            m = re.search(r"(\d+)w", bits[1])
            if m:
                width = int(m.group(1))
        if width >= best_width:
            best_url = url
            best_width = width
    return best_url


def normalize_ringside_image_url(url: str) -> str:
    u = html.unescape(str(url or "").replace("\\/", "/")).strip()
    if not u or u.startswith("data:"):
        return ""
    u = re.sub(r"\?.*$", "", u)
    u = u.replace("/wp-content/smush-avif/", "/wp-content/uploads/")
    if u.lower().endswith(".avif"):
        u = u[:-5]
    return u


def image_url_from_node(node: Tag, base_url: str) -> str:
    candidates: list[str] = []
    for attr in ["src", "data-src", "data-lazy-src", "data-original", "data-orig-src"]:
        value = node.get(attr)
        if value:
            candidates.append(str(value))
    for attr in ["srcset", "data-srcset", "data-lazy-srcset", "data-original-srcset"]:
        value = node.get(attr)
        if value:
            picked = pick_srcset_url(str(value))
            if picked:
                candidates.append(picked)
    for raw in candidates:
        url = normalize_ringside_image_url(absolute_url(base_url, raw))
        if url:
            return url
    return ""


def extract_embed_urls_from_text(raw: str, base_url: str) -> list[str]:
    text = html.unescape((raw or "").replace("\\/", "/"))
    out: list[str] = []
    seen: set[str] = set()
    for match in EMBED_URL_RE.findall(text):
        url = canonical_embed_url(absolute_url(base_url, match))
        if is_valid_editorial_embed_url(url) and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def extract_embed_url(node: Tag, base_url: str) -> str:
    candidates: list[str] = []
    for attr in ["src", "href", "cite", "data-url", "data-href", "data-src", "data-lazy-src", "data-embed-url", "data-permalink", "data-instgrm-permalink"]:
        value = node.get(attr)
        if value:
            candidates.append(str(value))
    lazy_html = decode_possible_rsn_lazy_embed_html(str(node.get("data-rsn-html") or ""))
    if lazy_html:
        candidates.extend(extract_embed_urls_from_text(lazy_html, base_url))
        try:
            lazy_soup = BeautifulSoup(lazy_html, "html.parser")
            for tag in lazy_soup.find_all(True):
                for attr in ["href", "src", "data-instgrm-permalink", "data-permalink"]:
                    value = tag.get(attr)
                    if value:
                        candidates.append(str(value))
        except Exception:
            pass
    for link in node.find_all("a", href=True):
        candidates.append(str(link.get("href")))
    candidates.extend(extract_embed_urls_from_text(str(node), base_url))
    for raw in candidates:
        url = canonical_embed_url(absolute_url(base_url, raw))
        if is_valid_editorial_embed_url(url):
            return url
    return ""


def table_rows(node: Tag) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in node.find_all("tr"):
        cells = [clean_text(cell.get_text(" ")) for cell in tr.find_all(["th", "td"])]
        if any(cells):
            rows.append(cells)
    return rows


def render_table(rows: list[list[str]], translations: dict[str, str], table_id: str) -> str:
    if not rows:
        return ""
    max_cols = max(len(r) for r in rows)
    out = ["<table class=\"owtv-data-table\">"]
    for ridx, row in enumerate(rows):
        tag = "th" if ridx == 0 else "td"
        row = (row + [""] * max_cols)[:max_cols]
        out.append("<tr>" + "".join(f"<{tag}>{html.escape(translations.get(f'{table_id}_r{ridx}_c{cidx}', value))}</{tag}>" for cidx, value in enumerate(row)) + "</tr>")
    out.append("</table>")
    return "".join(out)


def table_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    max_cols = max(len(r) for r in rows)
    rows = [(r + [""] * max_cols)[:max_cols] for r in rows]
    return "\n".join([" | ".join(rows[0]), " | ".join(["---"] * max_cols)] + [" | ".join(r) for r in rows[1:]])


def element_from_node(node: Tag, base_url: str) -> dict[str, Any] | None:
    name = (node.name or "").lower()
    classes = node_classes(node)
    if any(token in classes for token in ["share", "social-share", "gb-social", "follow", "newsletter"]):
        return None
    embed_url = extract_embed_url(node, base_url)
    from modules.meta_embeds import canonical_meta_url
    if canonical_meta_url(embed_url) and name in {"div", "blockquote"}:
        if not any(marker in classes for marker in ["instagram-media", "fb-post", "fb-video", "wp-block-embed", "rsn-lazy-embed"]):
            embed_url = ""
    if embed_url and (name in {"iframe", "blockquote", "figure", "div"} or any(x in classes for x in ["twitter", "tweet", "instagram", "embed", "youtube", "tiktok", "video"])):
        return {"type": "embed", "url": embed_url, "source_tag": name}
    if name in {"p", "li"}:
        text = clean_text(node.get_text(" "))
        terminal = is_high_confidence_source_terminal_boilerplate(text)
        if not terminal:
            text = strip_source_promotional_sentences(text)
        if (((is_bio_or_footer_text(text) or is_source_self_reference_text(text)) and not terminal)
                or any(p.search(text) for p in SOURCE_INTRO_PATTERNS)):
            return None
        # v93.26: do not infer quote blocks from quotation marks in normal paragraphs.
        # Only original source <blockquote> nodes are rendered as blockquotes.
        return {"type": "text", "text": text}
    if name in {"h2", "h3", "h4"}:
        text = clean_text(node.get_text(" "))
        if not text or is_bio_or_footer_text(text) or is_source_self_reference_text(text) or is_footer_start_text(text):
            return None
        return {"type": "heading", "level": int(name[1]), "text": text}
    if name == "blockquote":
        text = clean_text(node.get_text(" "))
        if len(text) < 8 or is_cta_text(text) or is_source_self_reference_text(text):
            return None
        return {"type": "quote", "text": text, "source_tag": "blockquote"}
    if name == "table":
        rows = table_rows(node)
        if rows:
            return {"type": "table", "rows": rows, "markdown": table_to_markdown(rows)}
    if name == "img":
        src = image_url_from_node(node, base_url)
        if not src:
            return None
        return {"type": "image", "url": src, "alt": clean_text(node.get("alt", ""))}
    return None


def sanitize_elements(elements: list[dict[str, Any]], featured_image: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cleaned: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    first_image_seen = False
    seen_embeds: set[str] = set()
    for element_index, item in enumerate(elements):
        idx = element_index + 1
        kind = item.get("type")
        text = clean_text(item.get("text", "")) if kind in {"text", "heading", "quote"} else ""
        reason = ""
        stop_after = False
        if kind == "embed":
            url = canonical_embed_url(str(item.get("url") or ""))
            item["url"] = url
            if not url or url in seen_embeds:
                reason = "duplicate_or_empty_embed"
            elif not is_valid_editorial_embed_url(url):
                reason = "non_editorial_embed_or_social_bar"
            else:
                seen_embeds.add(url)
        elif text and is_high_confidence_source_terminal_boilerplate(text):
            if is_terminal_source_boilerplate_position(elements, element_index):
                reason = "footer_start"
                stop_after = True
        elif text and is_footer_start_text(text):
            reason = "footer_start"
            stop_after = True
        elif text and kind != "quote" and any(p.search(text) for p in BIO_PATTERNS):
            reason = "bio_or_credit"
            stop_after = True
        elif text and is_cta_text(text):
            reason = "cta_or_comment_bait"
        elif kind == "image" and not first_image_seen:
            first_image_seen = True
            if same_image(item.get("url", ""), featured_image):
                reason = "duplicate_featured_image"
        elif kind == "image" and same_image(item.get("url", ""), featured_image) and cleaned:
            reason = "duplicate_featured_image"
        if reason:
            removed.append({"index": idx, "reason": reason, "item": item})
            if stop_after:
                break
            continue
        cleaned.append(item)
    return cleaned, removed



def recover_valid_x_status_embeds(raw_elements: list[dict[str, Any]], clean_elements: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    recovered: list[dict[str, Any]] = []
    recovered_debug: list[dict[str, Any]] = []
    clean_by_identity = {id(item) for item in clean_elements}
    clean_x_urls = {canonical_embed_url(str(item.get("url") or "")) for item in clean_elements if item.get("type") == "embed" and is_valid_x_status_url(str(item.get("url") or ""))}
    emitted_x_urls: set[str] = set()
    for idx, item in enumerate(raw_elements, start=1):
        if id(item) in clean_by_identity:
            recovered.append(item)
            if item.get("type") == "embed":
                emitted_x_urls.add(canonical_embed_url(str(item.get("url") or "")))
            continue
        if item.get("type") != "embed":
            continue
        url = canonical_embed_url(str(item.get("url") or ""))
        if not is_valid_x_status_url(url) or url in clean_x_urls or url in emitted_x_urls:
            continue
        recovered_item = dict(item)
        recovered_item["url"] = url
        recovered.append(recovered_item)
        emitted_x_urls.add(url)
        recovered_debug.append({"raw_index": idx, "reason": "recovered_valid_x_status_embed", "item": recovered_item})
    return recovered, recovered_debug

def extract_elements(source_url: str, raw_html: str) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    diagnostics: dict[str, Any] = {"dom_noise_reduction_enabled": False, "stage": "parse_html", "global_embed_recovery_enabled": False}
    soup = BeautifulSoup(raw_html, "html.parser")
    meta = extract_meta(soup, source_url)
    root = choose_article_root(soup)
    coverage_root = article_coverage_root(root)
    raw_elements: list[dict[str, Any]] = []
    removed_by_node: list[dict[str, Any]] = []
    seen_text: set[str] = set()
    scan_nodes = list(root.find_all(["h2", "h3", "h4", "p", "li", "blockquote", "table", "img", "iframe", "figure", "div"], recursive=True)) if root else []
    for node_idx, node in enumerate(scan_nodes, start=1):
        try:
            name = (node.name or "").lower()
            author_ui = False
            for ancestor in node.parents:
                if ancestor is root:
                    break
                if set(ancestor.get('class') or []) & {'rsn-author-bio', 'rsn-author-box', 'author-bio', 'authorbox', 'author-box'}:
                    author_ui = True
                    break
            if author_ui:
                removed_by_node.append({'node_index': node_idx, 'reason': 'author_container',
                                        'node_name': node.name})
                continue
            if name not in {"blockquote", "table", "figure", "div", "iframe"} and node.find_parent(["blockquote", "table", "figure"]):
                continue
            classes = node_classes(node)
            if name not in {"table", "blockquote", "iframe", "figure", "div"} and any(t in classes for t in ["share", "social", "newsletter", "related", "author-bio", "authorbox", "recommended", "spotlight"]):
                removed_by_node.append({"node_index": node_idx, "reason": "node_class_noise", "node_name": node.name, "classes": classes[:500], "text_preview": clean_text(node.get_text(" "))[:500]})
                continue
            item = element_from_node(node, source_url)
            if not item:
                continue
            if (coverage_root is not root and item['type'] in {'text', 'heading', 'quote', 'table'}
                    and not any(parent is coverage_root for parent in node.parents)):
                removed_by_node.append({'node_index': node_idx, 'reason': 'outside_editorial_body',
                                        'node_name': node.name})
                continue
            if item["type"] in {"text", "heading", "quote"}:
                key = text_key(item.get("text", ""))
                if not key or key in seen_text:
                    continue
                seen_text.add(key)
            if item["type"] == "table":
                key = text_key(item.get("markdown", ""))
                if not key or key in seen_text:
                    continue
                seen_text.add(key)
            raw_elements.append(item)
            if item["type"] in {"text", "quote"} and name in {"p", "li", "blockquote"}:
                from modules.editorial_media_links import capture_news_links, media_url
                if not is_cta_text(clean_text(node.get_text(" "))):
                    urls = capture_news_links(item, node, source_url)
                    if urls and media_url(item.get("text", "")):
                        raw_elements.pop()
                    raw_elements.extend({"type": "embed", "url": u, "source_tag": "editorial_link"} for u in urls)
        except Exception as exc:
            removed_by_node.append({"node_index": node_idx, "reason": "node_exception", "node_name": getattr(node, "name", ""), "error": str(exc)[:1000]})
    clean_elements, removed_by_sanitize = sanitize_elements(raw_elements, meta.get("featured_image", ""))
    clean_elements, recovered_x_embeds = recover_valid_x_status_embeds(raw_elements, clean_elements)
    diagnostics.update({
        "root_name": getattr(root, "name", ""),
        "root_text_chars": len(clean_text(root.get_text(" "))) if root else 0,
        "candidate_node_count": len(scan_nodes),
        "raw_element_count": len(raw_elements),
        "clean_element_count": len(clean_elements),
        "removed_by_node_count": len(removed_by_node),
        "removed_by_sanitize_count": len(removed_by_sanitize),
        "recovered_valid_x_status_embed_count": len(recovered_x_embeds),
        "table_count": sum(1 for e in clean_elements if e.get("type") == "table"),
        "quote_count": sum(1 for e in clean_elements if e.get("type") == "quote"),
        "embed_count": sum(1 for e in clean_elements if e.get("type") == "embed"),
        "stage": "extraction_finished",
    })
    diagnostics.update(assess_body_completeness(root, clean_elements, soup))
    return meta, raw_elements, clean_elements, removed_by_node + removed_by_sanitize + recovered_x_embeds, diagnostics


TERMINAL_TAIL_CATEGORIES = {
    "EDITORIAL", "BIO", "CTA", "TRANSCRIPT_NOTICE", "CREDIT_COPYRIGHT", "OTHER_BOILERPLATE",
}


def build_terminal_tail_prompt(title: str, source: str, blocks: list[dict[str, str]]) -> str:
    return f"""Classify the terminal article blocks below. Decide whether each block is actual editorial
content an OpenWrestlingTV reader should read (KEEP), or terminal publisher/author boilerplate (DROP).

KEEP conclusions, wrestler quotes, news facts, analysis, match information, and genuine legal or
editorial discussion. DROP only terminal author biographies, calls to action, transcript-production or
republication/credit notices, copyright/attribution boilerplate, and clearly promotional source footers.
Never DROP merely because words such as transcript, recording, copyright, credit, author, or source appear.

Return JSON only, with exactly one entry per supplied id and no other ids:
{{"decisions":[{{"id":"tail_1","decision":"KEEP","category":"EDITORIAL"}}]}}
decision must be KEEP or DROP; category must be one of EDITORIAL, BIO, CTA, TRANSCRIPT_NOTICE,
CREDIT_COPYRIGHT, OTHER_BOILERPLATE.

Article title: {title}
Source/domain: {source}
Terminal blocks:
{json.dumps(blocks, ensure_ascii=False, indent=2)}
"""


def call_terminal_tail_classifier(prompt: str, *, ledger_context: dict[str, Any]) -> tuple[str | None, str]:
    """Make the sanitizer's single, non-retrying inexpensive provider request."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = BOB_TERMINAL_TAIL_MODEL
    if not api_key:
        return None, model
    from google import genai  # type: ignore
    from google.genai import types  # type: ignore

    operation_id = make_operation_id("Bob", "terminal_tail_sanitizer", ledger_context.get("candidate_id") or ledger_context.get("url"))
    started = time.monotonic()
    client = None
    try:
        http_options = types.HttpOptions(
            timeout=REQUEST_TIMEOUT * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        client = genai.Client(api_key=api_key, http_options=http_options)
        response = client.models.generate_content(
            model=model, contents=prompt,
        )
        raw = getattr(response, "text", "") or ""
        record_gemini_attempt(
            response=response, agent="Bob", phase="terminal_tail_sanitizer", model_requested=model,
            status="called", reason="bob_terminal_tail_sanitizer", purpose="bob_terminal_tail_sanitizer",
            result="text" if raw.strip() else "empty_response", operation_id=operation_id,
            attempt_index=0, retry=False, fallback=False,
            latency_ms=max(0, int((time.monotonic() - started) * 1000)), **ledger_context,
        )
        return raw.strip(), model
    except Exception as exc:
        record_gemini_attempt(
            response=None, agent="Bob", phase="terminal_tail_sanitizer", model_requested=model,
            status="failed", reason="bob_terminal_tail_sanitizer", purpose="bob_terminal_tail_sanitizer",
            result=str(exc)[:500],
            operation_id=operation_id, attempt_index=0, retry=False, fallback=False,
            latency_ms=max(0, int((time.monotonic() - started) * 1000)), **ledger_context,
        )
        return None, model
    finally:
        try:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        except Exception:
            pass


def _parse_terminal_tail_decisions(raw: str, expected_ids: list[str]) -> dict[str, dict[str, str]] | None:
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.I).strip()
    try:
        payload = json.loads(cleaned)
    except Exception:
        return None
    rows = payload.get("decisions") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) != len(expected_ids):
        return None
    decisions: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        block_id = str(row.get("id") or "")
        decision = str(row.get("decision") or "").upper()
        category = str(row.get("category") or "").upper()
        if block_id not in expected_ids or block_id in decisions:
            return None
        if decision not in {"KEEP", "DROP"} or category not in TERMINAL_TAIL_CATEGORIES:
            return None
        if (decision == "KEEP") != (category == "EDITORIAL"):
            return None
        decisions[block_id] = {"decision": decision, "category": category}
    return decisions if set(decisions) == set(expected_ids) else None


def sanitize_terminal_tail(
    elements: list[dict[str, Any]], *, title: str = "", source: str = "",
    ledger_context: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fail-open semantic classification followed by deterministic suffix removal."""
    textual = [(index, item) for index, item in enumerate(elements) if item.get("type") in TRANSLATABLE_TYPES and clean_text(str(item.get("text") or ""))]
    tail = textual[-TERMINAL_TAIL_WINDOW:]
    telemetry: dict[str, Any] = {
        "semantic_tail_sanitizer_attempted": False,
        "semantic_tail_sanitizer_model": BOB_TERMINAL_TAIL_MODEL,
        "semantic_tail_blocks_examined": len(tail),
        "semantic_tail_blocks_removed": 0,
        "semantic_tail_removed_blocks": [],
        "semantic_tail_sanitizer_status": "no_tail" if not tail else "provider_failed",
        "semantic_tail_fail_open_used": False,
        "fail_open_used": False,
    }
    if not tail:
        return elements, telemetry
    request_blocks = [
        {"id": f"tail_{offset}", "type": str(item.get("type")), "text": clean_text(str(item.get("text") or ""))}
        for offset, (_, item) in enumerate(tail, start=1)
    ]
    telemetry["semantic_tail_sanitizer_attempted"] = True
    try:
        raw, model = call_terminal_tail_classifier(
            build_terminal_tail_prompt(title, source, request_blocks), ledger_context=ledger_context or {},
        )
    except Exception:
        raw, model = None, BOB_TERMINAL_TAIL_MODEL
    telemetry["semantic_tail_sanitizer_model"] = model
    if raw is None:
        telemetry["semantic_tail_fail_open_used"] = True
        telemetry["fail_open_used"] = True
        return elements, telemetry
    decisions = _parse_terminal_tail_decisions(raw, [block["id"] for block in request_blocks])
    if decisions is None:
        telemetry["semantic_tail_sanitizer_status"] = "malformed_response"
        telemetry["semantic_tail_fail_open_used"] = True
        telemetry["fail_open_used"] = True
        return elements, telemetry

    removable: list[tuple[int, str, str]] = []
    for (element_index, _), block in zip(reversed(tail), reversed(request_blocks)):
        result = decisions[block["id"]]
        if result["decision"] == "KEEP":
            break
        removable.append((element_index, block["id"], result["category"]))
    telemetry.update({
        "semantic_tail_blocks_removed": len(removable),
        "semantic_tail_removed_blocks": [
            {"id": block_id, "category": category} for _, block_id, category in reversed(removable)
        ],
        "semantic_tail_sanitizer_status": "validated",
    })
    if not removable:
        return elements, telemetry
    terminal_cutoff = min(row[0] for row in removable)
    return elements[:terminal_cutoff], telemetry


def build_translation_units(elements: list[dict[str, Any]]) -> list[dict[str, str]]:
    units: list[dict[str, str]] = []
    for idx, item in enumerate(elements, start=1):
        item["block_id"] = f"b{idx}"
        kind = item.get("type")
        if kind in TRANSLATABLE_TYPES:
            unit = {"id": item["block_id"], "type": str(kind), "text": str(item.get("translation_text") or item.get("text") or "")}
            if item.get("translation_text"):
                unit["inline_media_markers"] = True
            units.append(unit)
        elif kind == "table":
            rows = item.get("rows") if isinstance(item.get("rows"), list) else []
            for ridx, row in enumerate(rows):
                if isinstance(row, list):
                    for cidx, cell in enumerate(row):
                        if clean_text(str(cell)):
                            units.append({"id": f"{item['block_id']}_r{ridx}_c{cidx}", "type": "table_cell", "text": str(cell)})
    return units


def call_gemini(prompt: str, *, ledger_context: dict[str, Any] | None = None, model_chain: list[str] | None = None) -> tuple[str, str, list[str]]:
    from agents.canonical_event_ledger import OperationalAIRequest
    request = OperationalAIRequest("Bob", "translation_generation", item=ledger_context,
                                   reason_code="generate_translate_article")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    attempts: list[str] = []
    if not api_key:
        request.avoided("missing_api_key")
        return "", "missing_api_key", attempts
    last_error = ""
    try:
        from google import genai  # type: ignore
        client = genai.Client(api_key=api_key)
        operation_id = make_operation_id("Bob", "translate_article", (ledger_context or {}).get("candidate_id") or (ledger_context or {}).get("url"))
        chain = model_chain or MODEL_CHAIN
        for attempt_index, model in enumerate(chain):
            attempts.append(model)
            attempt = request.start(model, fallback=attempt_index > 0)
            started = time.monotonic()
            try:
                from modules.editorial_knowledge import record_dispatch
                record_dispatch(prompt, request=request, attempt=attempt, item=ledger_context)
                response = client.models.generate_content(model=model, contents=str(prompt))
                text = getattr(response, "text", "") or ""
                record_gemini_attempt(response=response, agent="Bob", phase="translate_article", model_requested=model, status="called", reason="generate_translate_article", result="text" if text.strip() else "empty_response", operation_id=operation_id, attempt_index=attempt_index, retry=False, fallback=attempt_index > 0, **(ledger_context or {}))
                if text.strip():
                    request.completed(attempt, max(0, int((time.monotonic() - started) * 1000)))
                    return text.strip(), model, attempts
                request.failed(attempt, error_class="validation",
                               error_terminal=attempt_index == len(chain) - 1,
                               latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                               reason_code="empty_response")
            except Exception as exc:
                last_error = f"{model}: {exc}"
                record_gemini_attempt(response=None, agent="Bob", phase="translate_article", model_requested=model, status="failed", reason="generate_translate_article", result=str(exc)[:500], operation_id=operation_id, attempt_index=attempt_index, retry=False, fallback=attempt_index > 0, **(ledger_context or {}))
                request.failed(attempt, error_class="upstream",
                               error_terminal=attempt_index == len(chain) - 1,
                               latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                               reason_code="provider_failure")
    except Exception as exc:
        last_error = f"genai_import_or_client_error: {exc}"
        request.initialization_failed()
    return "", last_error or "empty_response", attempts


def build_translation_prompt(item: dict[str, Any], meta: dict[str, str], units: list[dict[str, str]]) -> str:
    return f"""Sei Bob, traduttore di OpenWrestlingTV.

Traduci in italiano naturale e giornalistico SOLO i blocchi testuali indicati. Non devi ricostruire l'articolo completo: la sequenza HTML sara' ricostruita dal sistema preservando immagini, embed e tabelle.

REGOLE
- Non riassumere e non aggiungere informazioni.
- Bob non deve cercare media con Gemini: immagini, YouTube, Instagram/Reel, X/Twitter e altri embed sono estratti dal DOM prima della traduzione e vanno preservati nella sequenza originale.
- Conserva fedelmente il significato di ogni blocco.
- Se presenti, conserva esattamente i marcatori [OWTVLINK0] e [/OWTVLINK0] (e gli altri numeri), traducendo normalmente il testo racchiuso. Non inventare marcatori, URL o HTML.
- Le citazioni vanno tradotte integralmente.
- Rimuovi qualunque frase autoreferenziale della fonte originale che prometta monitoraggio, copertura futura, aggiornamenti o inviti a seguire Ringside News, WrestlingInc, Fightful o altri siti. Non tradurla.
- Mantieni nomi propri, promotion, show e termini wrestling quando appropriato.
- Usa terminologia wrestling italiana corretta e naturale.
- Rispondi SOLO in JSON valido.

Forma richiesta:
{{
  "title_it": "titolo italiano breve e non clickbait",
  "excerpt_it": "excerpt italiano breve",
  "translations": {{"b1": "traduzione blocco 1"}},
  "notes": []
}}

Metadati fonte:
URL: {item.get('url') or item.get('source_url')}
Titolo feed: {item.get('title')}
Titolo pagina: {meta.get('source_title')}
Descrizione: {meta.get('description')}
Categoria suggerita: {item.get('category_hint')}

BLOCCHI DA TRADURRE:
{json.dumps(units, ensure_ascii=False, indent=2)}
"""


def parse_bob_json_with_validity(raw: str) -> tuple[dict[str, Any], bool]:
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.I).strip()
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data, True
    except Exception:
        pass
    return {"title_it": "", "excerpt_it": "", "translations": {}, "notes": ["bob_json_parse_failed"]}, False


def parse_bob_json(raw: str) -> dict[str, Any]:
    """Backward-compatible parser used by diagnostics and benchmark tooling."""
    return parse_bob_json_with_validity(raw)[0]


def validate_translation(data: dict[str, Any], parse_valid: bool, units: list[dict[str, str]], source_title: str, alternate_source_title: str = "", source_description: str = "") -> dict[str, Any]:
    from modules.editorial_media_links import strip_link_markers
    marked_ids = {str(unit["id"]) for unit in units if unit.get("inline_media_markers")}
    if marked_ids:
        data = dict(data)
        if isinstance(data.get("translations"), dict):
            data["translations"] = {k: strip_link_markers(v) if str(k) in marked_ids and isinstance(v, str) else v for k,v in data["translations"].items()}
        units = [{**unit, "text": strip_link_markers(unit["text"])} if str(unit["id"]) in marked_ids else unit for unit in units]
    translations_object_valid = isinstance(data.get("translations"), dict)
    raw_translations = data.get("translations") if translations_object_valid else {}
    required = [str(unit["id"]) for unit in units]
    missing = [unit_id for unit_id in required if unit_id not in raw_translations]
    invalid_value_types = [unit_id for unit_id in required if unit_id in raw_translations and not isinstance(raw_translations[unit_id], str)]
    empty = [unit_id for unit_id in required if isinstance(raw_translations.get(unit_id), str) and not raw_translations[unit_id].strip()]
    translations = {str(k): v for k, v in raw_translations.items() if isinstance(v, str)}
    title_value = data.get("title_it")
    title_type_valid = isinstance(title_value, str)
    title = clean_text(title_value) if title_type_valid else ""
    excerpt_supplied = "excerpt_it" in data
    excerpt_value = data.get("excerpt_it")
    excerpt_type_valid = not excerpt_supplied or isinstance(excerpt_value, str)
    excerpt = clean_text(excerpt_value) if isinstance(excerpt_value, str) else ""
    excerpt_present = bool(excerpt)
    excerpt_evidence = excerpt_translation_evidence(source_description, excerpt) if excerpt_present else {
        "excerpt_likely_untranslated": False,
        "excerpt_residual_english": False,
        "excerpt_exact_source": False,
        "excerpt_near_source": False,
        "excerpt_source_similarity": None,
    }
    evidence = language_escape_evidence(
        source_title,
        title,
        {str(unit["id"]): str(unit.get("text") or "") for unit in units},
        translations,
        [("page", source_title), ("feed", alternate_source_title)],
        {str(unit["id"]): str(unit.get("type") or "") for unit in units},
    )
    reasons: list[str] = []
    if not parse_valid:
        reasons.append("invalid_bob_json")
    if not title:
        reasons.append("missing_title_it")
    if not title_type_valid:
        reasons.append("title_it_not_string")
    if not excerpt_type_valid:
        reasons.append("excerpt_it_not_string")
    if not translations_object_valid:
        reasons.append("translations_not_object")
    if missing:
        reasons.append("missing_translation_units")
    if empty:
        reasons.append("empty_translation_units")
    if invalid_value_types:
        reasons.append("translation_unit_not_string")
    if evidence["body_substantially_unchanged"]:
        reasons.append("unchanged_source_body")
    elif evidence["residual_english_body"]:
        reasons.append("residual_english_body")
    if evidence["title_likely_untranslated"]:
        reasons.append("untranslated_title")
    if excerpt_evidence["excerpt_likely_untranslated"]:
        reasons.append("untranslated_excerpt")
    elif excerpt_evidence["excerpt_residual_english"]:
        reasons.append("residual_english_excerpt")
    return {
        "valid": not reasons,
        "parse_valid": parse_valid,
        "title_present": bool(title),
        "title_type_valid": title_type_valid,
        "excerpt_present": excerpt_present,
        "excerpt_type_valid": excerpt_type_valid,
        "translations_object_valid": translations_object_valid,
        "required_units": len(required),
        "translated_units": len(required) - len(missing) - len(empty) - len(invalid_value_types),
        "missing_units": missing[:30],
        "empty_units": empty[:30],
        "invalid_value_type_units": invalid_value_types[:30],
        **evidence,
        **excerpt_evidence,
        "reasons": reasons,
    }


def render_body(elements: list[dict[str, Any]], translations: dict[str, str]) -> str:
    from modules.editorial_media_links import render_news_linked_text
    out: list[str] = []
    for item in elements:
        kind = item.get("type")
        block_id = str(item.get("block_id") or "")
        if kind == "heading":
            level = int(item.get("level") or 2)
            out.append(f"<h{level}>{html.escape(translations.get(block_id, str(item.get('text') or '')))}</h{level}>")
        elif kind == "text":
            out.append(f"<p>{render_news_linked_text(item, translations.get(block_id, str(item.get('text') or '')))}</p>")
        elif kind == "quote":
            out.append(f"<blockquote>{render_news_linked_text(item, translations.get(block_id, str(item.get('text') or '')))}</blockquote>")
        elif kind == "table":
            rows = item.get("rows") if isinstance(item.get("rows"), list) else []
            out.append(render_table(rows, translations, block_id))
        elif kind == "image":
            out.append(f"<!--IMAGE:{item.get('url', '')}-->")
        elif kind == "embed":
            url = canonical_embed_url(str(item.get("url") or ""))
            if is_valid_editorial_embed_url(url):
                out.append("\n" + html.escape(url) + "\n")
    return "\n".join(x for x in out if x).strip()


def report_was_published_or_attempted() -> bool:
    data = load_json(SIMONE_REPORT_STATUS_FILE, {})
    if not isinstance(data, dict):
        return False
    handoff = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
    if int(handoff.get("published", 0) or 0) > 0:
        return True
    if int(handoff.get("already_published", 0) or 0) > 0:
        return True
    # If Simone had ready reports but WordPress was not ready, keep the next news batch slightly smaller.
    # This avoids overloading the first good run after a report window while keeping the report as the editorial anchor.
    if int(handoff.get("wp_not_ready", 0) or 0) > 0:
        return True
    return False


def is_post_show_candidate(item: dict[str, Any]) -> bool:
    blob = " ".join(str(item.get(k) or "") for k in ["title", "source_title", "category_hint", "article_type", "reason", "ai_editorial_reason", "event_key"]).lower()
    show_terms = ["raw", "smackdown", "nxt", "dynamite", "collision", "clash", "forbidden door", "summer blockbuster", "paris", "king of the ring", "queen of the ring"]
    factual_terms = ["result", "results", "wins", "defeats", "title match", "match confirmed", "match revealed", "added", "returns", "return", "injury", "infortun", "announced", "scheduled", "set for", "confermato", "rivelato", "vittoria", "titolo"]
    article_type = str(item.get("article_type") or "").lower()
    if article_type in {"event_outcome", "match_announcement", "injury_update", "hard_news"}:
        return True
    return any(t in blob for t in show_terms) and any(t in blob for t in factual_terms)


def dynamic_article_capacity(decision: dict[str, Any], selected: list[dict[str, Any]]) -> tuple[int, str]:
    if report_was_published_or_attempted():
        return max(0, MAX_ARTICLES_WITH_REPORT), "report_run"
    post_show_count = sum(1 for item in selected if isinstance(item, dict) and is_post_show_candidate(item))
    if post_show_count >= 3:
        return max(MAX_ARTICLES_PER_RUN, POST_SHOW_MAX_ARTICLES), "post_show_event_heavy"
    return MAX_ARTICLES_PER_RUN, "normal"


def report_was_published_or_attempted() -> bool:
    data = load_json(SIMONE_REPORT_STATUS_FILE, {})
    if not isinstance(data, dict):
        return False
    handoff = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
    if int(handoff.get("published", 0) or 0) > 0:
        return True
    if int(handoff.get("already_published", 0) or 0) > 0:
        return True
    # If Simone had ready reports but WordPress was not ready, keep the next news batch slightly smaller.
    # This avoids overloading the first good run after a report window while keeping the report as the editorial anchor.
    if int(handoff.get("wp_not_ready", 0) or 0) > 0:
        return True
    return False


def is_post_show_candidate(item: dict[str, Any]) -> bool:
    blob = " ".join(str(item.get(k) or "") for k in ["title", "source_title", "category_hint", "article_type", "reason", "ai_editorial_reason", "event_key"]).lower()
    show_terms = ["raw", "smackdown", "nxt", "dynamite", "collision", "clash", "forbidden door", "summer blockbuster", "paris", "king of the ring", "queen of the ring"]
    factual_terms = ["result", "results", "wins", "defeats", "title match", "match confirmed", "match revealed", "added", "returns", "return", "injury", "infortun", "announced", "scheduled", "set for", "confermato", "rivelato", "vittoria", "titolo"]
    article_type = str(item.get("article_type") or "").lower()
    if article_type in {"event_outcome", "match_announcement", "injury_update", "hard_news"}:
        return True
    return any(t in blob for t in show_terms) and any(t in blob for t in factual_terms)


def dynamic_article_capacity(decision: dict[str, Any], selected: list[dict[str, Any]]) -> tuple[int, str]:
    if report_was_published_or_attempted():
        return max(0, MAX_ARTICLES_WITH_REPORT), "report_run"
    post_show_count = sum(1 for item in selected if isinstance(item, dict) and is_post_show_candidate(item))
    if post_show_count >= 3:
        return max(MAX_ARTICLES_PER_RUN, POST_SHOW_MAX_ARTICLES), "post_show_event_heavy"
    return MAX_ARTICLES_PER_RUN, "normal"


def report_was_published_or_attempted() -> bool:
    data = load_json(SIMONE_REPORT_STATUS_FILE, {})
    if not isinstance(data, dict):
        return False
    handoff = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
    if int(handoff.get("published", 0) or 0) > 0:
        return True
    if int(handoff.get("already_published", 0) or 0) > 0:
        return True
    # If Simone had ready reports but WordPress was not ready, keep the next news batch slightly smaller.
    # This avoids overloading the first good run after a report window while keeping the report as the editorial anchor.
    if int(handoff.get("wp_not_ready", 0) or 0) > 0:
        return True
    return False


def is_post_show_candidate(item: dict[str, Any]) -> bool:
    blob = " ".join(str(item.get(k) or "") for k in ["title", "source_title", "category_hint", "article_type", "reason", "ai_editorial_reason", "event_key"]).lower()
    show_terms = ["raw", "smackdown", "nxt", "dynamite", "collision", "clash", "forbidden door", "summer blockbuster", "paris", "king of the ring", "queen of the ring"]
    factual_terms = ["result", "results", "wins", "defeats", "title match", "match confirmed", "match revealed", "added", "returns", "return", "injury", "infortun", "announced", "scheduled", "set for", "confermato", "rivelato", "vittoria", "titolo"]
    article_type = str(item.get("article_type") or "").lower()
    if article_type in {"event_outcome", "match_announcement", "injury_update", "hard_news"}:
        return True
    return any(t in blob for t in show_terms) and any(t in blob for t in factual_terms)


def dynamic_article_capacity(decision: dict[str, Any], selected: list[dict[str, Any]]) -> tuple[int, str]:
    # ps1_planned_report_capacity: consolidated contract; legacy patches must preserve it.
    from agents.news_scheduling import REPORT_PUBLICATION_PLANNED
    report_run = REPORT_PUBLICATION_PLANNED.get()
    if report_run is None:
        report_run = report_was_published_or_attempted()
    if report_run:
        return max(0, MAX_ARTICLES_WITH_REPORT), "report_run"
    post_show_count = sum(1 for item in selected if isinstance(item, dict) and is_post_show_candidate(item))
    if post_show_count >= 3:
        return max(MAX_ARTICLES_PER_RUN, POST_SHOW_MAX_ARTICLES), "post_show_event_heavy"
    return MAX_ARTICLES_PER_RUN, "normal"


def article_package(item: dict[str, Any]) -> dict[str, Any]:
    url = str(item.get("url") or item.get("source_url") or "")
    package: dict[str, Any] = {"source_url": url, "source": item.get("source"), "source_title": item.get("title"), "category_hint": item.get("category_hint"), "menzo_score": item.get("score"), "status": "error", "created_at": utc_now(), "diagnostic_stage": "start"}
    if isinstance(item.get("scheduling_override"), dict):
        package["scheduling_override"] = dict(item["scheduling_override"])
    for _field in ["menzo_duplicate_checked", "menzo_duplicate_scope", "menzo_duplicate_decision", "menzo_authorized", "menzo_compared_with_url", "menzo_duplicate_reason", "menzo_new_fact", "menzo_winner_url", "menzo_duplicate_audit", "menzo_duplicate_comparisons"]:
        if _field in item:
            package[_field] = item[_field]
    try:
        raw = fetch_html(url)
        package["fetched_html_chars"] = len(raw)
        package["source_html_contains_embed_hint"] = bool(re.search(r"twitter-tweet|x\.com/.+?/status|twitter\.com/.+?/status|instagram\.com/(p|reel)|youtube\.com/(watch|embed|shorts)|youtu\.be/|iframe|youtube-nocookie", raw, re.I))
        meta, raw_elements, elements, removed, extraction_diag = extract_elements(url, raw)
        sanitizer_context = {
            "url": url,
            "title": item.get("title") or meta.get("source_title"),
            "candidate_id": item.get("candidate_id") or item.get("id") or item.get("semantic_id"),
            "source_id": item.get("source_id") or item.get("source"),
        }
        elements, semantic_tail_telemetry = sanitize_terminal_tail(
            elements,
            title=str(item.get("title") or meta.get("source_title") or ""),
            source=str(item.get("source") or urlparse(url).netloc),
            ledger_context=sanitizer_context,
        )
        package.update(semantic_tail_telemetry)
        contract_diag = extraction_diag
        if semantic_tail_telemetry["semantic_tail_blocks_removed"] > 0:
            contract_diag = dict(extraction_diag)
            contract_diag.update({
                "clean_element_count": len(elements),
                "structured_article_body": "",
                "structured_article_body_chars": 0,
                "structured_coverage_ratio": None,
                "structured_token_overlap_ratio": None,
            })
        canonical_source_body = source_body.contract_from_elements(url, elements, contract_diag)
        if canonical_source_body:
            package["canonical_source_body"] = canonical_source_body
        units = build_translation_units(elements)
        package.update({
            "meta": meta,
            "extraction_diagnostics": extraction_diag,
            "raw_element_count": len(raw_elements),
            "clean_element_count": len(elements),
            "translation_unit_count": len(units),
            "removed_before_gemini": len(removed),
            "removed_elements_debug": removed[:30],
            "raw_elements_preview": raw_elements[:30],
            "elements": elements,
            "element_counts": {kind: sum(1 for e in elements if e.get("type") == kind) for kind in ["text", "heading", "quote", "table", "image", "embed"]},
        })
        if not elements or not units:
            package["status"] = "extraction_empty"
            package["diagnostic_stage"] = "extraction_empty"
            return package
        prompt = build_translation_prompt(item, meta, units)
        package["translation_prompt_preview"] = prompt[:AUDIT_CHARS]
        routing = bob_model_routing(item)
        package.update({"bob_model_routing_v95_4": True, "selected_model_chain_kind": routing["kind"], "selected_model_chain_reason": routing["reason"], "native_score": routing["native_score"], "priority_label": routing["priority_label"], "article_type": routing["article_type"], "selected_model_chain": routing["chain"]})
        translated, model_or_error, attempts = call_gemini(prompt, ledger_context={"url": url, "title": item.get("title") or meta.get("source_title"), "candidate_id": item.get("candidate_id") or item.get("id") or item.get("semantic_id"), "source_id": item.get("source_id") or item.get("source"), "selected_model_chain_kind": routing["kind"], "selected_model_chain_reason": routing["reason"], "native_score": routing["native_score"], "priority_label": routing["priority_label"], "article_type": routing["article_type"]}, model_chain=routing["chain"])
        package["translation_chain_attempted"] = attempts
        package["translation_model"] = model_or_error
        package["translation_used"] = bool(translated)
        if translated:
            package["translation_raw_response_preview"] = translated[:AUDIT_CHARS]
            data, parse_valid = parse_bob_json_with_validity(translated)
            translations = data.get("translations") if isinstance(data.get("translations"), dict) else {}
            translations = {str(k): v for k, v in translations.items() if isinstance(v, str)}
            validation = validate_translation(data, parse_valid, units, str(meta.get("source_title") or ""), str(item.get("title") or ""), str(meta.get("description") or ""))
            package["translation_validation"] = validation
            package["bob_notes"] = data.get("notes") if isinstance(data.get("notes"), list) else []
            package["translation_missing_units"] = validation["missing_units"]
            if validation["valid"]:
                package["title_it"] = clean_text(str(data.get("title_it") or ""))
                package["body_html"] = render_body(elements, translations)
                package["ordinary_link_diagnostics"] = {
                    key: sum(int(e.get("ordinary_link_render", {}).get(key, 0)) for e in elements)
                    for key in ("captured", "inline", "fallback", "lost")
                }
                package["ordinary_link_diagnostics"]["excluded"] = sum(int(e.get("ordinary_links_excluded", 0)) for e in elements)
                package["excerpt_it"] = clean_text(str(data.get("excerpt_it") or ""))
                package["status"] = "ready_for_alfred"
                package["diagnostic_stage"] = "ready_for_alfred"
            else:
                package["title_it"] = ""
                package["body_html"] = ""
                package["excerpt_it"] = ""
                package["status"] = "translation_validation_failed"
                package["diagnostic_stage"] = "translation_validation_failed"
        else:
            fallback = {u["id"]: u["text"] for u in units}
            package["title_it"] = meta.get("source_title") or item.get("title") or ""
            package["body_html"] = render_body(elements, fallback)
            package["excerpt_it"] = meta.get("description", "")
            package["bob_notes"] = ["translation_unavailable", model_or_error]
            package["status"] = "extraction_ready_translation_pending"
            package["diagnostic_stage"] = "translation_pending"
    except Exception as exc:
        package["error"] = str(exc)[:1200]
        package["traceback_preview"] = traceback.format_exc()[-4000:]
        package["status"] = "error"
    return package


def run_bob(menzo_decision: dict[str, Any] | None = None) -> dict[str, Any]:
    decision = menzo_decision if isinstance(menzo_decision, dict) else load_json(MENZO_DECISIONS_FILE, {})
    selected = decision.get("selected", []) if isinstance(decision, dict) else []
    if not isinstance(selected, list):
        selected = []
    selected_total = len(selected)
    active_selection = decision.get("decision_authority") == "editorial_director"
    def active_must(item: Any) -> bool:
        editorial = item.get("editorial_director") if isinstance(item, dict) else None
        return bool(active_selection and isinstance(editorial, dict) and
                    editorial.get("editorial_class") == "MUST_PUBLISH")
    ordinary = [item for item in selected if not active_must(item)]
    capacity_input = ordinary if active_selection else selected
    capacity, capacity_reason = dynamic_article_capacity(
        decision if isinstance(decision, dict) else {}, capacity_input)
    if active_selection:
        must_selected = [item for item in selected if active_must(item)]
        urgency_selected = [item for item in ordinary if
            isinstance(item.get("scheduling_override"), dict) and
            item["scheduling_override"].get("reason") == "show_news_urgency_pre_report"]
        urgency_ids = {id(item) for item in urgency_selected}
        remaining_ordinary = [item for item in ordinary if id(item) not in urgency_ids]
        selected = must_selected + (urgency_selected + remaining_ordinary)[:capacity]
        ordinary_left_out_by_capacity = max(0, len(ordinary) - capacity)
        must_left_out_by_capacity = 0
    else:
        selected = selected[:capacity]
        ordinary_left_out_by_capacity = max(0, selected_total - len(selected))
        must_left_out_by_capacity = 0
    publishable_left_out_by_capacity = ordinary_left_out_by_capacity
    print(f"[BOB v93.39] Avvio traduzione a blocchi | selected={len(selected)}/{selected_total} capacity={capacity} reason={capacity_reason} left_out={publishable_left_out_by_capacity}", flush=True)
    articles = [article_package(item) for item in selected if isinstance(item, dict)]
    result = {
        "agent": "Bob",
        "version": BOB_VERSION,
        "generated_at": utc_now(),
        "mode": "block_translation_prudent_embed_cleanup",
        "policy": {
            "clean_before_gemini": True,
            "gemini_receives_only_text_units": True,
            "preserve_sequence_outside_gemini": True,
            "preserve_embeds_as_plain_url_lines": True,
            "filter_source_social_bars": True,
            "filter_author_bios_before_gemini": True,
            "filter_cta_before_gemini": True,
            "recover_embeds_from_raw_html": False,
            "embed_urls_require_post_or_video_shape": True,
            "preserve_quotes_as_blockquote": "source_blockquote_only",
            "preserve_tables_as_html_tables": True,
            "ordered_elements": ["text", "heading", "quote", "table", "image", "embed"],
            "model_chain": MODEL_CHAIN,
            "bob_model_routing_v95_4": True,
            "premium_model_chain": BOB_PREMIUM_MODEL_CHAIN,
            "standard_model_chain": BOB_STANDARD_MODEL_CHAIN,
            "bob_title_chain_mode": BOB_TITLE_CHAIN_MODE,
            "max_articles_per_run": MAX_ARTICLES_PER_RUN,
            "max_articles_with_report": MAX_ARTICLES_WITH_REPORT,
            "post_show_max_articles": POST_SHOW_MAX_ARTICLES,
            "dynamic_article_capacity": True,
            "max_articles_with_report": MAX_ARTICLES_WITH_REPORT,
            "post_show_max_articles": POST_SHOW_MAX_ARTICLES,
            "dynamic_article_capacity": True,
            "max_articles_with_report": MAX_ARTICLES_WITH_REPORT,
            "post_show_max_articles": POST_SHOW_MAX_ARTICLES,
            "dynamic_article_capacity": True,
            "prompt_family": "v92_historical_natural_full_translation_blocks",
            "diagnostic_mode": True,
            "fallback_mode": False,
        },
        "input": {"menzo_version": decision.get("version") if isinstance(decision, dict) else None,
                  "selected_count": selected_total, "selected_processed": len(selected),
                  "ordinary_capacity": capacity, "capacity": capacity, "capacity_reason": capacity_reason,
                  "ordinary_left_out_by_capacity": ordinary_left_out_by_capacity,
                  "must_left_out_by_capacity": must_left_out_by_capacity},
        "articles": articles,
        "handoff": {
            "ready_for_alfred": sum(1 for a in articles if a.get("status") == "ready_for_alfred"),
            "translation_pending": sum(1 for a in articles if a.get("status") == "extraction_ready_translation_pending"),
            "translation_validation_failed": sum(1 for a in articles if a.get("status") == "translation_validation_failed"),
            "errors": sum(1 for a in articles if a.get("status") == "error"),
            "extraction_empty": sum(1 for a in articles if a.get("status") == "extraction_empty"),
            "publishable_left_out_by_capacity": publishable_left_out_by_capacity,
            "ordinary_left_out_by_capacity": ordinary_left_out_by_capacity,
            "must_left_out_by_capacity": must_left_out_by_capacity,
            "bob_premium_articles": sum(1 for a in articles if a.get("selected_model_chain_kind") == "premium"),
            "bob_standard_articles": sum(1 for a in articles if a.get("selected_model_chain_kind") == "standard"),
        },
        "postprocess": {"capacity": capacity, "ordinary_capacity": capacity,
                        "capacity_reason": capacity_reason, "selected_total_before_capacity": selected_total,
                        "selected_processed": len(selected),
                        "publishable_left_out_by_capacity": publishable_left_out_by_capacity,
                        "ordinary_left_out_by_capacity": ordinary_left_out_by_capacity,
                        "must_left_out_by_capacity": must_left_out_by_capacity},
    }
    write_json(ARTIFACT_BOB_FILE, result)
    write_json(BOB_ARTICLES_FILE, result)
    print("[BOB V96.4A] Pacchetti pronti | ready={ready} pending={pending} validation_failed={validation_failed} empty={empty} errors={errors}".format(ready=result["handoff"]["ready_for_alfred"], pending=result["handoff"]["translation_pending"], validation_failed=result["handoff"]["translation_validation_failed"], empty=result["handoff"]["extraction_empty"], errors=result["handoff"]["errors"]), flush=True)
    return result


if __name__ == "__main__":
    out = run_bob()
    print(json.dumps(out.get("handoff", {}), ensure_ascii=False, indent=2))
