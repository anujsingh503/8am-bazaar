import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import xml.etree.ElementTree as ET
import requests

# भारतीय समय (IST)
IST = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(IST)
window_start_ist = now_ist - timedelta(hours=24)

# Workflow को तेज़ (30-60s के भीतर) रखने के लिए अनुवाद सीमा
MAX_TRANSLATE_ITEMS = 80
MAX_TOTAL_ITEMS = 350

BSE_RSS_URLS = [
    "https://www.bseindia.com/data/xml/announcements.xml",
    "https://www.bseindia.com/data/xml/Notices.xml",
]

NSE_RSS_URLS = [
    "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",
    "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",
    "https://nsearchives.nseindia.com/content/RSS/Corporate_action.xml",
]

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/xml,text/xml,application/xhtml+xml,*/*;q=0.9",
    "Accept-Language": "en-US,en;q=0.9",
}

# गैर-ऑर्डर / सामान्य कॉर्पोरेट या म्यूचुअल फंड शब्द — इन पर 'New Order' नहीं लगेगा
NON_ORDER_TERMS = [
    "memorandum of understanding",
    " mou",
    "mou ",
    "spurt in volume",
    "open offer",
    "development agreement",
    "loan agreement",
    "board meeting",
    "record date",
    "clarification",
    "trading window",
    "postal ballot",
    "shareholding pattern",
    "credit rating",
    "mutual fund",
    "floater fund",
    "index fund",
    "hybrid fund",
    "arbitrage fund",
    "elss",
    "idcw",
    "nav",
    "expense ratio",
    "current expense ratio",
]

# केवल वास्तविक ऑर्डर / कॉन्ट्रैक्ट वाले शब्द
STRICT_ORDER_TERMS = [
    "bagging of order",
    "bagged order",
    "bagged an order",
    "received order",
    "received an order",
    "receiving order",
    "work order",
    "purchase order",
    "letter of award",
    "loa",
    "contract worth",
    "order worth",
    "order of rs",
    "order of inr",
    "new order",
]

# वास्तविक ट्रेडिंग टिकर / सिंबल मैप (संख्यात्मक कोड के बजाय साफ़ सिंबल के लिए)
KNOWN_TICKERS = {
    "ongc": "ONGC",
    "oil and natural gas": "ONGC",
    "swiggy": "SWIGGY",
    "nbcc": "NBCC",
    "nhpc": "NHPC",
    "nfl": "NFL",
    "national fertilizers": "NFL",
    "hcc": "HCC",
    "hindustan construction": "HCC",
    "muthoot fincorp": "MUTHOOTFIN",
    "share india": "SHAREINDIA",
    "reliance industries": "RELIANCE",
    "tata consultancy": "TCS",
    "infosys": "INFY",
    "hdfc bank": "HDFCBANK",
    "icici bank": "ICICIBANK",
    "state bank of india": "SBIN",
    "bharti airtel": "BHARTIARTL",
    "irctc": "IRCTC",
    "rvnl": "RVNL",
    "rail vikas nigam": "RVNL",
    "hal": "HAL",
    "hindustan aeronautics": "HAL",
    "bel": "BEL",
    "bharat electronics": "BEL",
    "bhel": "BHEL",
    "gail": "GAIL",
    "ntpc": "NTPC",
    "power grid": "POWERGRID",
    "coal india": "COALINDIA",
}

_translation_cache = {}
_http_session = requests.Session()
_http_session.headers.update({"User-Agent": BASE_HEADERS["User-Agent"]})


def clean_text(raw: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", no_tags).strip()


def translate_en_to_hi(text: str) -> str:
    """अंग्रेज़ी टेक्स्ट को तेज़ और timeout-safe तरीके से हिंदी में अनुवाद करता है।"""
    cleaned = clean_text(text)
    if not cleaned:
        return ""
    if cleaned in _translation_cache:
        return _translation_cache[cleaned]

    if re.search(r"[\u0900-\u097f]", cleaned):
        _translation_cache[cleaned] = cleaned
        return cleaned

    try:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=en&tl=hi&dt=t&q={quote(cleaned[:2400])}"
        )
        resp = _http_session.get(url, timeout=5)
        resp.raise_for_status()
        data = resp.json()
        parts = [seg[0] for seg in (data[0] or []) if seg and seg[0]]
        if parts:
            result = clean_text("".join(parts))
            _translation_cache[cleaned] = result
            return result
    except Exception:
        pass

    _translation_cache[cleaned] = cleaned
    return cleaned


def classify_tag(title: str, desc: str) -> str:
    text = f" {clean_text(title).lower()} {clean_text(desc).lower()} "

    if any(ex in text for ex in NON_ORDER_TERMS):
        if "dividend" in text or "bonus" in text or "split" in text:
            return "Corporate Action"
        if "result" in text or "financial" in text:
            return "Results"
        return "Latest News"

    if any(k in text for k in STRICT_ORDER_TERMS):
        return "New Order"

    if "dividend" in text or "bonus" in text or "split" in text:
        return "Corporate Action"
    if "result" in text or "financial" in text:
        return "Results"
    return "Latest News"


def extract_company_and_symbol(raw_title: str, exchange: str):
    """कंपनी का नाम और बिना numeric code के Buy/Sell ट्रेडिंग सिंबल निकालता है।"""
    head = raw_title.split("-")[0].strip() if "-" in raw_title else raw_title[:65].strip()
    company_clean = re.sub(r"\s*\([^()]+\)\s*", " ", head).strip()
    company_clean = re.sub(r"\s+", " ", company_clean).strip() or head

    lower_comp = company_clean.lower()
    for key_phrase, ticker in KNOWN_TICKERS.items():
        if re.search(rf"\b{re.escape(key_phrase)}\b", lower_comp):
            return company_clean, f"{exchange}: {ticker}"

    # NSE/Title में pure alphabetic ticker (जैसे ONGC, SWIGGY, NBCC, NHPC, NFL, HCC) ढूंढें
    parts = [p.strip() for p in raw_title.split("-") if p.strip()]
    for p in parts[:3]:
        token = re.sub(r"[^A-Za-z&]", "", p)
        if token.isupper() and 2 <= len(token) <= 15 and token not in {"BSE", "NSE", "LTD", "LIMITED"}:
            return company_clean, f"{exchange}: {token}"

    # Fallback: company नाम से बिना अंक के साफ़ uppercase सिंबल बनाएं
    words = re.findall(r"[A-Za-z]+", company_clean)
    stop = {
        "limited", "ltd", "pvt", "private", "co", "company", "corp",
        "corporation", "india", "of", "the", "and", "securities", "enterprises",
        "projects", "infratech", "industries", "services", "holdings", "group"
    }
    meaningful = [w.upper() for w in words if w.lower() not in stop]
    if meaningful:
        symbol = "".join(meaningful[:2])[:12] if len(meaningful[0]) <= 5 else meaningful[0][:12]
    else:
        symbol = re.sub(r"[^A-Za-z]", "", company_clean)[:12].upper() or "STOCK"

    return company_clean, f"{exchange}: {symbol}"


def extract_highlights_en(text: str) -> str:
    amounts = re.findall(
        r"(?:rs\.?|inr|₹|usd|\$)?\s*\d+(?:,\d+)*(?:\.\d+)?\s*(?:crore|cr\.?|lakh|lac|million|billion|mw|gw|km|tonnes?)",
        text or "",
        flags=re.IGNORECASE,
    )
    return ", ".join(dict.fromkeys(a.strip() for a in amounts[:5]))


def build_detailed_hindi_summary(
    title_en: str,
    desc_en: str,
    tag: str,
    should_translate: bool,
    company_en: str = "",
    exchange: str = "",
    published_at: str = "",
) -> str:
    """ऑर्डर/फ़ाइलिंग की मुख्य राशि, संदर्भ और विस्तृत जानकारी हिंदी में तैयार करता है।"""
    clean_title = clean_text(title_en)
    clean_desc = clean_text(desc_en)

    if not clean_desc or clean_desc.lower() == clean_title.lower():
        full_en = clean_title
    elif clean_title.lower() in clean_desc.lower():
        full_en = clean_desc
    else:
        full_en = f"{clean_title}. {clean_desc}".strip()

    highlights_en = extract_highlights_en(full_en)

    if should_translate:
        detail_hi = translate_en_to_hi(full_en[:1500])
        highlights_hi = translate_en_to_hi(highlights_en) if highlights_en else ""
    else:
        detail_hi = full_en[:1500]
        highlights_hi = highlights_en

    type_label = {
        "New Order": "प्रकार: नया ऑर्डर / कॉन्ट्रैक्ट अपडेट",
        "Results": "प्रकार: वित्तीय नतीजे / रिपोर्ट अपडेट",
        "Corporate Action": "प्रकार: कॉर्पोरेट एक्शन",
    }.get(tag, "प्रकार: एक्सचेंज अपडेट / सूचना")

    lines = [type_label]
    if company_en:
        ex_part = f" ({exchange})" if exchange else ""
        lines.append(f"कंपनी: {company_en}{ex_part}")
    if highlights_hi:
        lines.append(f"मुख्य राशि / आँकड़े: {highlights_hi}")
    if detail_hi:
        lines.append(f"विस्तृत विवरण: {detail_hi}")
    if published_at:
        lines.append(f"समय: {published_at}")

    return "\n".join(lines)


def clean_key(company: str, title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", f"{company[:20]}{title[:35]}".lower())


def is_within_24h_window(pub_date_raw: str) -> bool:
    """पिछले 24 घंटों के भीतर के अपडेट्स फ़िल्टर करता है।"""
    if not pub_date_raw:
        return True
    try:
        dt = parsedate_to_datetime(pub_date_raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        else:
            dt = dt.astimezone(IST)
        return window_start_ist <= dt <= now_ist
    except Exception:
        return True


def parse_rss_items(xml_bytes: bytes, exchange: str):
    parsed = []
    root = ET.fromstring(xml_bytes)
    for item in root.findall(".//item"):
        raw_title = clean_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        raw_desc = clean_text(item.findtext("description") or "")
        pub_date = (item.findtext("pubDate") or now_ist.strftime("%d %b %Y, %I:%M %p IST")).strip()

        if not raw_title or not is_within_24h_window(pub_date):
            continue

        # कंपनी का नाम, ट्रेडिंग सिंबल और NSE/BSE अंग्रेज़ी में ही रखें
        company_en, trading_symbol = extract_company_and_symbol(raw_title, exchange)
        tag = classify_tag(raw_title, raw_desc)

        parsed.append({
            "exchange": exchange,
            "company": company_en,
            "trading_symbol": trading_symbol,
            "_raw_title": raw_title,
            "_raw_desc": raw_desc,
            "title": raw_title,
            "summary": raw_desc if raw_desc else raw_title,
            "tag": tag,
            "published_at": pub_date,
            "source_url": link,
        })
    return parsed


def fetch_all_updates():
    start_ts = time.time()
    all_items = []
    seen_keys = set()

    # 1. BSE कॉर्पोरेट फ़ीड
    for url in BSE_RSS_URLS:
        try:
            resp = requests.get(url, headers=BASE_HEADERS, timeout=12)
            resp.raise_for_status()
            for entry in parse_rss_items(resp.content, "BSE"):
                key = clean_key(entry["company"], entry["_raw_title"])
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_items.append(entry)
            print(f"BSE fetched: {url} (total so far: {len(all_items)})")
        except Exception as e:
            print(f"BSE fetch warning ({url}): {e}")

    # 2. NSE सेशन कुकी और कॉर्पोरेट फ़ीड
    nse_session = requests.Session()
    nse_session.headers.update(BASE_HEADERS)
    try:
        nse_session.get("https://www.nseindia.com", timeout=8)
    except Exception as e:
        print(f"NSE cookie warning: {e}")

    for url in NSE_RSS_URLS:
        try:
            resp = nse_session.get(url, timeout=12)
            resp.raise_for_status()
            for entry in parse_rss_items(resp.content, "NSE"):
                key = clean_key(entry["company"], entry["_raw_title"])
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_items.append(entry)
            print(f"NSE fetched: {url} (total so far: {len(all_items)})")
        except Exception as e:
            print(f"NSE fetch warning ({url}): {e}")

    # नए ऑर्डर्स को प्राथमिकता (ऊपर) दिखाने के लिए सॉर्ट करें
    all_items.sort(key=lambda x: 0 if x["tag"] == "New Order" else 1)
    selected = all_items[:MAX_TOTAL_ITEMS]

    print(f"Translating top {min(len(selected), MAX_TRANSLATE_ITEMS)} of {len(selected)} items to Hindi...")
    for idx, item in enumerate(selected, start=1):
        should_translate = idx <= MAX_TRANSLATE_ITEMS and (time.time() - start_ts) < 90
        raw_t = item.pop("_raw_title")
        raw_d = item.pop("_raw_desc")

        item["title"] = translate_en_to_hi(raw_t) if should_translate else raw_t
        item["summary"] = build_detailed_hindi_summary(
            raw_t,
            raw_d,
            item["tag"],
            should_translate,
            company_en=item["company"],
            exchange=item["exchange"],
            published_at=item["published_at"],
        )
        item["id"] = idx

        if idx % 20 == 0 or idx == len(selected):
            print(f"Processed {idx}/{len(selected)} items in {round(time.time() - start_ts, 1)}s")

    return selected


def main():
    os.makedirs("data", exist_ok=True)
    updates = fetch_all_updates()

    window_label = f"{window_start_ist.strftime('%d %b, %I:%M %p')} से {now_ist.strftime('%d %b, %I:%M %p IST')}"

    payload = {
        "brand": "8AM Bazaar",
        "last_updated_ist": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
        "coverage_window": window_label,
        "total_updates": len(updates),
        "disclaimer": "यह डेटा केवल सूचना के उद्देश्य से है। यह किसी भी प्रकार की Buy/Sell या निवेश की सलाह नहीं है।",
        "updates": updates,
    }

    with open("data/updates.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"8AM Bazaar updated with {len(payload['updates'])} items ({window_label})")


if __name__ == "__main__":
    main()