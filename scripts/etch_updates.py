import json
import os
import re
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
import requests
import xml.etree.ElementTree as ET

# भारतीय समय (IST)
IST = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(IST)
window_start_ist = now_ist - timedelta(hours=24)

BSE_RSS_URLS = [
    "https://www.bseindia.com/data/xml/announcements.xml",
    "https://www.bseindia.com/data/xml/Notices.xml"
]

NSE_RSS_URLS = [
    "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",
    "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",
    "https://nsearchives.nseindia.com/content/RSS/Corporate_action.xml"
]

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/xml,text/xml,application/xhtml+xml,*/*;q=0.9",
    "Accept-Language": "en-US,en;q=0.9"
}

ORDER_KEYWORDS = [
    "order", "contract", "award", "work order",
    "letter of intent", "loi", "mou", "bagged", "project", "tender"
]

def classify_tag(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    if any(k in text for k in ORDER_KEYWORDS):
        return "New Order"
    if "dividend" in text or "bonus" in text or "split" in text:
        return "Corporate Action"
    if "result" in text or "financial" in text:
        return "Results"
    return "Latest News"

def clean_key(company: str, title: str) -> str:
    return re.sub(r'[^a-z0-9]', '', f"{company[:20]}{title[:35]}".lower())

def is_within_24h_window(pub_date_raw: str) -> bool:
    """कल सुबह 8:00 AM से आज सुबह 7:59 AM (पिछले 24 घंटे) के भीतर के अपडेट्स फ़िल्टर करता है।"""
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
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        pub_date = (item.findtext("pubDate") or now_ist.strftime("%d %b %Y, %I:%M %p IST")).strip()

        if not title or not is_within_24h_window(pub_date):
            continue

        company = title.split("-")[0].strip() if "-" in title else title[:45]
        tag = classify_tag(title, desc)

        parsed.append({
            "exchange": exchange,
            "company": company,
            "title": title,
            "summary": desc if desc else title,
            "tag": tag,
            "published_at": pub_date,
            "source_url": link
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
        "updates": updates[:350]
    }

    with open("data/updates.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"8AM Bazaar updated with {len(payload['updates'])} items ({window_label})")

if __name__ == "__main__":
    main()