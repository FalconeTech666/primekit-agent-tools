from __future__ import annotations

import hashlib
import html
import json
import re
import time
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from ..core import berlin_now, sha256_file, write_json, write_text


DOMAIN_ID = "Prime-employment-amazon-de"
MARKETPLACE = "Amazon marketplace"
MAX_BYTES = 2_000_000
MAX_VISIBLE_TEXT_CHARS = 80_000
DEFAULT_USER_AGENT = (
    "PrimePrimeResearchSnapshot/0.1 "
    "(local manual allowlist; contact: local-user)"
)

BLOCKED_PATTERNS = (
    "captcha",
    "robot check",
    "enter the characters you see below",
    "sorry, we just need to make sure",
    "automated access",
    "unusual traffic",
)

__all__ = [
    "load_research_manifest",
    "build_research_snapshot",
    "render_evidence_markdown",
]


class VisibleTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
        if tag == "title":
            self._in_title = True
        if tag in {"br", "p", "div", "li", "tr", "h1", "h2", "h3"}:
            self.text_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"} and self._skip_depth:
            self._skip_depth -= 1
        if tag == "title":
            self._in_title = False
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3"}:
            self.text_parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self.title_parts.append(text)
        self.text_parts.append(text)

    @property
    def title(self) -> str | None:
        return _clean_whitespace(" ".join(self.title_parts)) or None

    @property
    def visible_text(self) -> str:
        return _clean_whitespace(" ".join(self.text_parts))[:MAX_VISIBLE_TEXT_CHARS]


def load_research_manifest(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return {"urls": payload}
    if not isinstance(payload, dict):
        raise ValueError("Research manifest must be a JSON object or list of URLs.")
    return payload


def build_research_snapshot(
    *,
    urls: Iterable[str],
    output_dir: str | Path,
    query: str,
    domain_id: str = DOMAIN_ID,
    marketplace: str = MARKETPLACE,
    delay_seconds: float = 1.0,
    timeout_seconds: float = 20.0,
    max_pages: int = 20,
    user_agent: str = DEFAULT_USER_AGENT,
) -> dict[str, Any]:
    allowlist = [str(url).strip() for url in urls if str(url).strip()]
    if not allowlist:
        raise ValueError("At least one explicit URL is required.")
    if len(allowlist) > max_pages:
        raise ValueError(f"URL allowlist contains {len(allowlist)} URLs; max-pages is {max_pages}.")
    if delay_seconds < 0:
        raise ValueError("delay_seconds cannot be negative.")

    destination = Path(output_dir)
    snapshots_dir = destination / "snapshots"
    snapshots_dir.mkdir(parents=True, exist_ok=True)

    created_at = berlin_now().isoformat(timespec="seconds")
    snapshots: list[dict[str, Any]] = []
    for index, url in enumerate(allowlist, start=1):
        if index > 1 and delay_seconds:
            time.sleep(delay_seconds)
        snapshots.append(
            _snapshot_url(
                url=url,
                index=index,
                snapshots_dir=snapshots_dir,
                created_at=created_at,
                domain_id=domain_id,
                marketplace=marketplace,
                query=query,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
            )
        )

    evidence = [_rank_snapshot(snapshot, query=query, marketplace=marketplace) for snapshot in snapshots]
    evidence.sort(key=lambda row: (-row["score"], row["url"]))
    for rank, row in enumerate(evidence, start=1):
        row["rank"] = rank

    evidence_payload = {
        "tool_id": "research.snapshot-source-ranker",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "query": query,
        "created_at": created_at,
        "allowlist_count": len(allowlist),
        "summary": {
            "snapshot_count": len(snapshots),
            "successful_count": sum(1 for item in snapshots if item["fetch_status"] == "fetched"),
            "blocked_count": sum(1 for item in snapshots if item.get("blocked_or_captcha")),
            "failed_count": sum(1 for item in snapshots if item["fetch_status"] == "failed"),
            "top_score": evidence[0]["score"] if evidence else 0,
        },
        "evidence": evidence,
        "external_action_taken": False,
    }

    snapshot_payload = {
        "tool_id": "research.snapshot-source-ranker",
        "domain_id": domain_id,
        "marketplace": marketplace,
        "query": query,
        "created_at": created_at,
        "allowlist": allowlist,
        "snapshots": snapshots,
        "external_action_taken": False,
    }

    snapshot_json = write_json(destination / "research-snapshot.json", snapshot_payload)
    evidence_json = write_json(destination / "evidence-table.json", evidence_payload)
    evidence_md = write_text(destination / "evidence-table.md", render_evidence_markdown(evidence_payload))

    outputs = [snapshot_json, evidence_json, evidence_md]
    for snapshot in snapshots:
        for key in ("raw_path", "text_path"):
            if snapshot.get(key):
                outputs.append(Path(snapshot[key]))

    return {
        "snapshot": snapshot_payload,
        "evidence": evidence_payload,
        "markdown": render_evidence_markdown(evidence_payload),
        "outputs": [str(path) for path in outputs],
    }


def render_evidence_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Research Evidence Table",
        "",
        f"Query: {payload.get('query') or ''}",
        f"Marketplace: {payload.get('marketplace') or ''}",
        f"Created: {payload.get('created_at') or ''}",
        "",
        "| Rank | Score | Source | Freshness | Title | Key signals | URL |",
        "| ---: | ---: | --- | --- | --- | --- | --- |",
    ]
    for row in payload.get("evidence", []):
        signals = row.get("signals") or {}
        signal_text = _signals_summary(signals)
        lines.append(
            "| "
            + " | ".join(
                [
                    str(row.get("rank") or ""),
                    str(row.get("score") or 0),
                    _escape_md(str(row.get("source_kind") or "")),
                    _escape_md(str(row.get("freshness_status") or "")),
                    _escape_md(str(row.get("title") or ""))[:160],
                    _escape_md(signal_text)[:180],
                    _escape_md(str(row.get("url") or "")),
                ]
            )
            + " |"
        )

    summary = payload.get("summary") or {}
    lines.extend(
        [
            "",
            "## Summary",
            f"- Snapshots: {summary.get('snapshot_count', 0)}",
            f"- Successful: {summary.get('successful_count', 0)}",
            f"- Blocked/CAPTCHA suspected: {summary.get('blocked_count', 0)}",
            f"- Failed: {summary.get('failed_count', 0)}",
            "",
            "## Safety",
            "- Only explicit allowlist URLs are fetched.",
            "- No login, CAPTCHA bypass, form submission, crawling or external write action is performed.",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def _snapshot_url(
    *,
    url: str,
    index: int,
    snapshots_dir: Path,
    created_at: str,
    domain_id: str,
    marketplace: str,
    query: str,
    timeout_seconds: float,
    user_agent: str,
) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https", "file"}:
        raise ValueError(f"Unsupported URL scheme for explicit allowlist: {parsed.scheme or '<empty>'}")

    snapshot_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    raw_path = snapshots_dir / f"{index:03d}-{snapshot_id}.raw"
    text_path = snapshots_dir / f"{index:03d}-{snapshot_id}.txt"
    base = {
        "snapshot_id": snapshot_id,
        "domain_id": domain_id,
        "marketplace": marketplace,
        "query": query,
        "url": url,
        "retrieved_at": created_at,
        "fetch_status": "failed",
        "status_code": None,
        "content_type": None,
        "content_sha256": None,
        "raw_path": None,
        "text_path": None,
        "text_sha256": None,
        "title": None,
        "visible_text_chars": 0,
        "truncated": False,
        "blocked_or_captcha": False,
        "signals": {},
        "error": None,
    }

    try:
        request: str | Request
        if parsed.scheme in {"http", "https"}:
            request = Request(
                url,
                headers={
                    "User-Agent": user_agent,
                    "Accept": "text/html,text/plain;q=0.9,*/*;q=0.1",
                },
            )
        else:
            request = url
        with urlopen(request, timeout=timeout_seconds) as response:
            body = response.read(MAX_BYTES + 1)
            truncated = len(body) > MAX_BYTES
            if truncated:
                body = body[:MAX_BYTES]
            status_code = getattr(response, "status", None) or 200
            content_type = response.headers.get("content-type", "application/octet-stream")
            final_url = response.geturl()
    except (OSError, URLError, TimeoutError, ValueError) as error:
        base["error"] = str(error)
        return base

    suffix = ".html" if _looks_like_html(content_type, url, body) else ".txt"
    raw_path = raw_path.with_suffix(suffix)
    raw_path.write_bytes(body)
    text, title = _visible_text(body, content_type=content_type, url=url)
    text_path.write_text(text, encoding="utf-8", newline="\n")

    blocked = _looks_blocked(title=title, visible_text=text)
    base.update(
        {
            "url": final_url,
            "fetch_status": "fetched",
            "status_code": status_code,
            "content_type": content_type,
            "content_sha256": sha256_file(raw_path),
            "raw_path": str(raw_path),
            "text_path": str(text_path),
            "text_sha256": sha256_file(text_path),
            "title": title,
            "visible_text_chars": len(text),
            "truncated": truncated,
            "blocked_or_captcha": blocked,
            "signals": _extract_signals(text, title=title, url=final_url),
        }
    )
    return base


def _visible_text(body: bytes, *, content_type: str, url: str) -> tuple[str, str | None]:
    text = _decode_body(body, content_type)
    if _looks_like_html(content_type, url, body):
        parser = VisibleTextExtractor()
        parser.feed(text)
        return parser.visible_text, parser.title
    cleaned = _clean_whitespace(text)[:MAX_VISIBLE_TEXT_CHARS]
    title = cleaned[:120] if cleaned else None
    return cleaned, title


def _decode_body(body: bytes, content_type: str) -> str:
    charset_match = re.search(r"charset=([\w.-]+)", content_type or "", flags=re.I)
    encodings = [charset_match.group(1)] if charset_match else []
    encodings.extend(["utf-8", "cp1252", "latin-1"])
    for encoding in encodings:
        try:
            return body.decode(encoding, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")


def _looks_like_html(content_type: str, url: str, body: bytes) -> bool:
    if "html" in (content_type or "").lower():
        return True
    if url.lower().endswith((".html", ".htm")):
        return True
    return body.lstrip().lower().startswith((b"<!doctype html", b"<html"))


def _extract_signals(text: str, *, title: str | None, url: str) -> dict[str, Any]:
    full_text = f"{title or ''}\n{text}"
    signals: dict[str, Any] = {}
    asins = sorted(set(re.findall(r"\bB0[A-Z0-9]{8}\b", full_text)))
    prices = _extract_prices(full_text)
    rating = _first_match(
        full_text,
        (
            r"([0-5](?:[.,]\d)?)\s*(?:von|out of)\s*5",
            r"rating[:\s]+([0-5](?:[.,]\d)?)",
        ),
    )
    reviews = _first_match(
        full_text,
        (
            r"([\d.,\s]+)\s*(?:Sternebewertungen|Bewertungen|ratings|reviews)\b",
            r"(?:reviews|ratings)[:\s]+([\d.,\s]+)",
        ),
    )
    bsr = _first_match(
        full_text,
        (
            r"(?:Nr\.|#)\s*([\d.,\s]+)\s+(?:in|im)\s+([^|<\n]{3,80})",
            r"Best Sellers Rank[:\s#]+([\d.,\s]+)\s+in\s+([^|<\n]{3,80})",
        ),
    )
    dates = _extract_dates(full_text)
    if asins:
        signals["asins"] = asins[:5]
    if prices:
        signals["prices_eur"] = prices[:5]
    if rating:
        signals["rating"] = rating.replace(",", ".").strip()
    if reviews:
        signals["review_count_text"] = _clean_whitespace(reviews)
    if bsr:
        signals["bsr_text"] = _clean_whitespace(bsr)
    if dates:
        signals["dates"] = dates[:5]
        signals["latest_date"] = max(dates)
    parsed = urlparse(url)
    if parsed.netloc:
        signals["host"] = parsed.netloc.lower()
    return signals


def _rank_snapshot(snapshot: Mapping[str, Any], *, query: str, marketplace: str) -> dict[str, Any]:
    url = str(snapshot.get("url") or "")
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    title = str(snapshot.get("title") or "")
    signals = dict(snapshot.get("signals") or {})
    visible_text = ""
    text_path = snapshot.get("text_path")
    if text_path and Path(text_path).exists():
        visible_text = Path(text_path).read_text(encoding="utf-8")[:20_000]

    source_kind = _source_kind(host=host, url=url, marketplace=marketplace)
    score = 0
    reasons: list[str] = []
    if snapshot.get("fetch_status") == "fetched":
        score += 20
        reasons.append("fetched")
    else:
        score -= 30
        reasons.append("failed")
    if snapshot.get("blocked_or_captcha"):
        score -= 40
        reasons.append("blocked_or_captcha")

    source_bonus = {
        "primary-marketplace": 30,
        "official-primary": 25,
        "public-page": 10,
        "local-fixture": 8,
        "unknown": 0,
    }.get(source_kind, 0)
    score += source_bonus
    if source_bonus:
        reasons.append(source_kind)

    title_relevance = len(_tokens(query) & _tokens(title))
    text_relevance = len(_tokens(query) & _tokens(visible_text[:5000]))
    relevance_score = min(25, title_relevance * 6 + text_relevance * 3)
    score += relevance_score
    if relevance_score:
        reasons.append(f"relevance={relevance_score}")

    for key in ("prices_eur", "rating", "review_count_text", "bsr_text", "asins"):
        if signals.get(key):
            score += 4
    freshness_status, freshness_score = _freshness(signals.get("latest_date"))
    score += freshness_score
    if freshness_status != "unknown":
        reasons.append(f"freshness={freshness_status}")
    if snapshot.get("truncated"):
        score -= 5
        reasons.append("truncated")

    return {
        "rank": None,
        "score": max(0, int(score)),
        "source_kind": source_kind,
        "freshness_status": freshness_status,
        "domain_id": snapshot.get("domain_id"),
        "marketplace": snapshot.get("marketplace"),
        "url": url,
        "title": title,
        "status_code": snapshot.get("status_code"),
        "blocked_or_captcha": bool(snapshot.get("blocked_or_captcha")),
        "signals": signals,
        "content_sha256": snapshot.get("content_sha256"),
        "text_sha256": snapshot.get("text_sha256"),
        "raw_path": snapshot.get("raw_path"),
        "text_path": snapshot.get("text_path"),
        "retrieved_at": snapshot.get("retrieved_at"),
        "reasons": reasons,
    }


def _source_kind(*, host: str, url: str, marketplace: str) -> str:
    if urlparse(url).scheme == "file":
        return "local-fixture"
    if marketplace == "Amazon marketplace" and (host == "Amazon marketplace" or host.endswith(".Amazon marketplace")):
        return "primary-marketplace"
    if host.endswith("aboutAmazon marketplace") or host.endswith("sellercentral.Amazon marketplace"):
        return "official-primary"
    if host:
        return "public-page"
    return "unknown"


def _freshness(value: Any) -> tuple[str, int]:
    if not value:
        return "unknown", 0
    try:
        observed = date.fromisoformat(str(value)[:10])
    except ValueError:
        return "unknown", 0
    today = berlin_now().date()
    age_days = (today - observed).days
    if age_days < 0:
        return "dated-future", 3
    if age_days <= 30:
        return "fresh", 15
    if age_days <= 180:
        return "recent", 8
    return "stale", -5


def _extract_prices(text: str) -> list[float]:
    values: list[float] = []
    patterns = (
        r"€\s*([0-9]{1,4}(?:[.,][0-9]{2}))",
        r"\bEUR\s*([0-9]{1,4}(?:[.,][0-9]{2}))",
        r"([0-9]{1,4}(?:[.,][0-9]{2}))\s*€",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.I):
            try:
                values.append(float(match.group(1).replace(",", ".")))
            except ValueError:
                continue
    unique: list[float] = []
    for value in values:
        if value not in unique:
            unique.append(value)
    return unique


def _extract_dates(text: str) -> list[str]:
    dates = set(re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", text))
    for day, month, year in re.findall(r"\b(\d{1,2})\.(\d{1,2})\.(20\d{2})\b", text):
        try:
            dates.add(date(int(year), int(month), int(day)).isoformat())
        except ValueError:
            continue
    return sorted(dates)


def _first_match(text: str, patterns: Iterable[str]) -> str | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if not match:
            continue
        if len(match.groups()) > 1:
            return " ".join(group for group in match.groups() if group)
        return match.group(1)
    return None


def _looks_blocked(*, title: str | None, visible_text: str) -> bool:
    haystack = f"{title or ''}\n{visible_text[:2000]}".casefold()
    return any(pattern in haystack for pattern in BLOCKED_PATTERNS)


def _tokens(text: str) -> set[str]:
    return {
        token.casefold()
        for token in re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9_-]+", text.replace("_", " "))
        if len(token) > 2
    }


def _signals_summary(signals: Mapping[str, Any]) -> str:
    parts: list[str] = []
    if signals.get("asins"):
        parts.append("ASIN " + ", ".join(str(item) for item in signals["asins"]))
    if signals.get("prices_eur"):
        parts.append("prices " + ", ".join(f"€{float(item):.2f}" for item in signals["prices_eur"][:3]))
    if signals.get("rating"):
        parts.append(f"rating {signals['rating']}")
    if signals.get("review_count_text"):
        parts.append(f"reviews {signals['review_count_text']}")
    if signals.get("bsr_text"):
        parts.append(f"BSR {signals['bsr_text']}")
    if signals.get("latest_date"):
        parts.append(f"date {signals['latest_date']}")
    return "; ".join(parts)


def _clean_whitespace(value: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", value)).strip()


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")

