import json
import os
import re
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import xml.etree.ElementTree as ET
import requests

# भारतीय समय (IST)
IST = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(IST)
window_start_ist = now_ist - timedelta(hours=24)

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

# गैर-ऑर्डर / सामान्य कॉर्पोरेट शब्द — इन पर 'New Order' नहीं लगेगा
EXCLUDE_ORDER_TERMS = [
    "memorandum of understanding",
    " mou",
    "mou ",
    "spurt in volume",
    "open offer",
    "development agreement",
    "board meeting",
    "record date",
    "clarification",
    "trading window",
    "postal ballot",
    "shareholding pattern",
    "credit rating",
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

_translation_cache = {}


def clean_text(raw: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", no_tags).strip()


def translate_en_to_hi(text: str) -> str:
    """अंग्रेज़ी विवरण को हिंदी में अनुवाद करता है; असफल होने पर मूल टेक्स्ट सुरक्षित रखता है।"""
    cleaned = clean_text(text)
    if not cleaned:
        return ""
    if cleaned in _translation_cache:
        return _translation_cache[cleaned]

    # यदि पहले से हिंदी अक्षर मौजूद हैं
    if re.search(r"[\u0900-\u097f]", cleaned):
        _translation_cache[cleaned] = cleaned
        return cleaned

    # 1. deep-translator उपलब्ध हो तो उसका उपयोग करें
    try:
        from deep_translator import GoogleTranslator

        translated = GoogleTranslator(source="en", target="hi").translate(cleaned[:4500])
        if translated and translated.strip():
            result = clean_text(translated)
            _translation_cache[cleaned] = result
            return result
    except Exception:
        pass

    # 2. हल्का HTTP fallback
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=en&tl=hi&dt=t&q={quote(cleaned[:3000])}"
        )
        resp = requests.get(url, timeout=10)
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

    # पहले स्पष्ट non-order / general मामलों को बाहर रखें
    if any(ex in text for ex in EXCLUDE_ORDER_TERMS):
        if "dividend" in text or "bonus" in text or "split" in text:
            return "Corporate Action"
        if "result" in text or "financial" in text:
            return "Results"
        return "Latest News"

    # केवल ठोस ऑर्डर / कॉन्ट्रैक्ट पर 'New Order'
    if any(k in text for k in STRICT_ORDER_TERMS):
        return "New Order"

    if "dividend" in text or "bonus" in text or "split" in text:
        return "Corporate Action"
    if "result" in text or "financial" in text:
        return "Results"
    return "Latest News"


def build_detailed_hindi_summary(title_en: str, desc_en: str, tag: str) -> str:
    """ऑर्डर/फ़ाइलिंग की मुख्य राशि, विषय और विस्तृत जानकारी हिंदी में तैयार करता है।"""
    full_en = clean_text(desc_en) if clean_text(desc_en) else clean_text(title_en)
    combined_en = f"{clean_text(title_en)}. {full_en}".strip()

    # राशि / क्षमता / मात्रा जैसे मुख्य आँकड़े निकालें
    amounts = re.findall(
        r"(?:rs\.?|inr|₹|usd|\$)?\s*\d+(?:,\d+)*(?:\.\d+)?\s*(?:crore|cr\.?|lakh|lac|million|billion|mw|gw|km|tonnes?)",
        combined_en,
        flags=re.IGNORECASE,
    )
    highlights_en = ", ".join(dict.fromkeys(a.strip() for a in amounts[:4]))

    # विषय (Subject) यदि मौजूद हो
    subj_match = re.search(r"\|?\s*SUBJECT\s*:\s*([^|]+)", combined_en, flags=re.IGNORECASE)
    subject_en = subj_match.group(1).strip() if subj_match else ""

    # विवरण को पर्याप्त लंबाई (लगभग 650 अक्षर) के साथ हिंदी में अनुवाद करें
    detail_hi = translate_en_to_hi(full_en[:650])
    subject_hi = translate_en_to_hi(subject_en) if subject_en else ""
    highlights_hi = translate_en_to_hi(highlights_en) if highlights_en else ""

    lines = []
    if tag == "New Order":
        lines.append("प्रकार: नया ऑर्डर / कॉन्ट्रैक्ट अपडेट")
    elif tag == "Results":
        lines.append("प्रकार: वित्तीय नतीजे / रिपोर्ट अपडेट")
    elif tag == "Corporate Action":
        lines.append("प्रकार: कॉर्पोरेट एक्शन")
    else:
        lines.append("प्रकार: एक्सचेंज अपडेट / सूचना")

    if highlights_hi:
        lines.append(f"मुख्य राशि / विवरण: {highlights_hi}")
    if subject_hi:
        lines.append(f"विषय: {subject_hi}")
    if detail_hi:
        lines.append(f"विस्तृत जानकारी: {detail_hi}")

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

        # कंपनी का नाम और NSE/BSE अंग्रेज़ी में ही रखें
        company_en = raw_title.split("-")[0].strip() if "-" in raw_title else raw_title[:45].strip()
        tag = classify_tag(raw_title, raw_desc)

        # शीर्षक और विस्तृत विवरण हिंदी में
        title_hi = translate_en_to_hi(raw_title)
        summary_hi = build_detailed_hindi_summary(raw_title, raw_desc, tag)

        parsed.append({
            "exchange": exchange,
            "company": company_en,
            "title": title_hi or raw_title,
            "summary": summary_hi or (raw_desc if raw_desc else raw_title),
            "tag": tag,
            "published_at": pub_date,
            "source_url": link,
        })
    return parsed


def fetch_all_updates():
    all_items = []
    seen_keys = set()

    # 1. BSE कॉर्पोरेट फ़ीड
    for url in BSE_RSS_URLS:
        try:
            resp = requests.get(url, headers=BASE_HEADERS, timeout=20)
            resp.raise_for_status()
            for entry in parse_rss_items(resp.content, "BSE"):
                key = clean_key(entry["company"], entry["title"])
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_items.append(entry)
        except Exception as e:
            print(f"BSE fetch warning ({url}): {e}")

    # 2. NSE सेशन कुकी और कॉर्पोरेट फ़ीड
    session = requests.Session()
    session.headers.update(BASE_HEADERS)
    try:
        session.get("https://www.nseindia.com", timeout=15)
    except Exception as e:
        print(f"NSE cookie warning: {e}")

    for url in NSE_RSS_URLS:
        try:
            resp = session.get(url, timeout=20)
            resp.raise_for_status()
            for entry in parse_rss_items(resp.content, "NSE"):
                key = clean_key(entry["company"], entry["title"])
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_items.append(entry)
        except Exception as e:
            print(f"NSE fetch warning ({url}): {e}")

    # नए ऑर्डर्स को प्राथमिकता (ऊपर) दिखाने के लिए सॉर्ट करें
    all_items.sort(key=lambda x: 0 if x["tag"] == "New Order" else 1)

    for idx, item in enumerate(all_items, start=1):
        item["id"] = idx

    return all_items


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
        "updates": updates[:350],
    }

    with open("data/updates.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"8AM Bazaar updated with {len(payload['updates'])} items ({window_label})")


if __name__ == "__main__":
    main()