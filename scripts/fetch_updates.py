import html
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import xml.etree.ElementTree as ET
import requests

try:
    from deep_translator import GoogleTranslator
except Exception:
    GoogleTranslator = None

# भारतीय समय (IST)
IST = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(IST)
window_start_ist = now_ist - timedelta(hours=24)

# सभी चुने गए आइटम्स का हिंदी अनुवाद सुनिश्चित करने की सीमा
MAX_TRANSLATE_ITEMS = 250
MAX_TOTAL_ITEMS = 250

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

# केवल Equity रखना है — Mutual Fund, NAV, FMP, Index, ETF, Debt/Bond/NCD/CP/Fund को बाहर रखें
NON_EQUITY_SKIP_TERMS = [
    "nav upload",
    "net asset value",
    "declaration of nav",
    "mf nav",
    "nav",
    "fixed maturity plan",
    "fmp",
    "mutual fund",
    "floating interest fund",
    "floater fund",
    "index fund",
    "hybrid fund",
    "arbitrage fund",
    "long-short fund",
    "elss",
    "idcw",
    "expense ratio",
    "current expense ratio",
    "scheme information document",
    "statement of additional information",
    "etf",
    "exchange traded fund",
    "nifty",
    "sensex",
    "bank nifty",
    "finnifty",
    "midcap select",
    "index",
    "reit",
    "invit",
    "debenture",
    "non-convertible",
    "ncd",
    "commercial paper",
    "redemption",
    "interest payment",
    "coupon",
    "amc",
    "asset management company",
    "asset management",
]

# गैर-ऑर्डर शब्द — इन पर 'New Order' टैग नहीं लगेगा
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
    "appointment",
    "appointed",
    "director",
    "resignation",
    "allotment",
    "warrant",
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

# वास्तविक Equity ट्रेडिंग टिकर / सिंबल मैप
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
_gt_translator = GoogleTranslator(source="en", target="hi") if GoogleTranslator else None


def clean_text(raw: str) -> str:
    decoded = html.unescape(raw or "")
    no_tags = re.sub(r"<[^>]+>", " ", decoded)
    return re.sub(r"\s+", " ", no_tags).strip()


def has_hindi(text: str) -> bool:
    return bool(re.search(r"[\u0900-\u097f]", text or ""))


def translate_en_to_hi(text: str, retries: int = 2) -> str:
    """अंग्रेज़ी टेक्स्ट को हिंदी में अनुवाद करता है; सफल न होने पर खाली स्ट्रिंग लौटाता है ताकि अधूरा अंग्रेज़ी न दिखे।"""
    cleaned = clean_text(text)
    if not cleaned:
        return ""
    if cleaned in _translation_cache:
        return _translation_cache[cleaned]

    if has_hindi(cleaned) and not re.search(r"[A-Za-z]{4,}", cleaned):
        _translation_cache[cleaned] = cleaned
        return cleaned

    snippet = cleaned[:1800]

    for attempt in range(retries + 1):
        if _gt_translator is not None:
            try:
                translated = _gt_translator.translate(snippet)
                if translated and has_hindi(translated):
                    result = clean_text(translated)
                    _translation_cache[cleaned] = result
                    time.sleep(0.1)
                    return result
            except Exception:
                pass

        try:
            url = (
                "https://translate.googleapis.com/translate_a/single"
                f"?client=gtx&sl=en&tl=hi&dt=t&q={quote(snippet)}"
            )
            resp = _http_session.get(url, timeout=6)
            resp.raise_for_status()
            data = resp.json()
            parts = [seg[0] for seg in (data[0] or []) if seg and seg[0]]
            if parts:
                result = clean_text("".join(parts))
                if has_hindi(result):
                    _translation_cache[cleaned] = result
                    time.sleep(0.1)
                    return result
        except Exception:
            pass

        time.sleep(0.25 * (attempt + 1))

    return ""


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
    """कंपनी का नाम और बिना numeric code के Equity ट्रेडिंग सिंबल निकालता है।"""
    head = raw_title.split("-")[0].strip() if "-" in raw_title else raw_title[:65].strip()
    company_clean = re.sub(r"\s*\([^()]+\)\s*", " ", head).strip()
    company_clean = re.sub(r"\s+", " ", company_clean).strip() or head

    lower_comp = company_clean.lower()
    for key_phrase, ticker in KNOWN_TICKERS.items():
        if re.search(rf"\b{re.escape(key_phrase)}\b", lower_comp):
            return company_clean, f"{exchange}: {ticker}"

    parts = [p.strip() for p in raw_title.split("-") if p.strip()]
    for p in parts[:3]:
        token = re.sub(r"[^A-Za-z&]", "", p)
        if token.isupper() and 2 <= len(token) <= 15 and token not in {"BSE", "NSE", "LTD", "LIMITED"}:
            return company_clean, f"{exchange}: {token}"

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


def clean_nse_raw_fields(raw_str: str) -> str:
    """NSE फीड के |SUBJECT:, Start Date, Close Date जैसे कच्चे लेबल को साफ़ करता है।"""
    text = clean_text(raw_str)
    text = re.sub(r"\|?\s*SUBJECT\s*:\s*", " — विषय: ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bStart\s*Date\s*:\s*[^|]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bClose\s*Date\s*:\s*[^|]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bRecord\s*Date\s*:\s*[^|]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\|\s*", " ", text)
    text = re.sub(r"\s*\(\d+\)\s*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def build_detailed_hindi_summary(
    title_en: str,
    desc_en: str,
    tag: str,
    should_translate: bool,
) -> str:
    """केवल 'विस्तृत विवरण:' के भीतर पूर्ण हिंदी में 5-6 लाइन का साफ़, बिना दोहराव वाला विवरण बनाता है।"""
    clean_title = clean_nse_raw_fields(title_en)
    clean_desc = clean_nse_raw_fields(desc_en)

    body_en = clean_desc if clean_desc else clean_title
    if not body_en or body_en.lower() == clean_title.lower():
        body_en = clean_title

    combined_en = f"{clean_title}. {body_en}".strip()
    highlights_en = extract_highlights_en(combined_en)

    body_hi = translate_en_to_hi(body_en[:1500]) if should_translate else ""
    highlights_hi = translate_en_to_hi(highlights_en) if (should_translate and highlights_en) else ""

    if not body_hi:
        lower_tmp = combined_en.lower()
        if "clarification" in lower_tmp:
            body_hi = (
                "स्टॉक एक्सचेंज ने कंपनी से हालिया फाइलिंग या कारोबारी विषय पर स्पष्टीकरण मांगा है "
                "और कंपनी के जवाब से जुड़ी स्थिति साझा की है"
            )
        elif tag == "New Order":
            body_hi = "कंपनी ने नए कार्य आदेश या व्यावसायिक अनुबंध से जुड़ी महत्वपूर्ण जानकारी एक्सचेंज को दी है"
        elif tag == "Results":
            body_hi = "कंपनी ने वित्तीय नतीजों या बोर्ड बैठक से जुड़ी आधिकारिक सूचना स्टॉक एक्सचेंज में दर्ज की है"
        elif tag == "Corporate Action":
            body_hi = "कंपनी ने शेयरधारकों से जुड़ी कॉर्पोरेट कार्रवाई की आधिकारिक सूचना एक्सचेंज को प्रस्तुत की है"
        else:
            body_hi = "कंपनी ने अपने कारोबार और नियामकीय अनुपालन से जुड़ी आधिकारिक सूचना स्टॉक एक्सचेंज को दी है"

    lower_all = combined_en.lower()
    if highlights_hi:
        context_line = (
            f"इस घोषणा में {highlights_hi} से जुड़े आँकड़े भी शामिल हैं, जिनसे परियोजना या कारोबार के "
            f"आकार और संभावित व्यावसायिक महत्व का अंदाज़ा लगाया जा सकता है।"
        )
    elif "director" in lower_all or "appointment" in lower_all or "appointed" in lower_all:
        context_line = (
            "यह कदम कंपनी के निदेशक मंडल या प्रबंधन से जुड़ी प्रशासनिक एवं गवर्नेंस प्रक्रिया का हिस्सा है, "
            "जिसका उद्देश्य नेतृत्व संरचना से जुड़े बदलावों की पारदर्शी जानकारी साझा करना है।"
        )
    elif "analyst" in lower_all or "investor" in lower_all or "meet" in lower_all:
        context_line = (
            "यह सूचना विश्लेषकों या संस्थागत निवेशकों के साथ प्रस्तावित बैठक या संवाद से जुड़ी है, "
            "जिसमें कंपनी के कारोबार और सामान्य अपडेट्स पर चर्चा होती है।"
        )
    elif "dividend" in lower_all or "bonus" in lower_all or "split" in lower_all or "record date" in lower_all:
        context_line = (
            "यह शेयरधारकों से जुड़ी इक्विटी कॉर्पोरेट कार्रवाई की सूचना है, इसलिए पात्रता की शर्तों "
            "और निर्धारित समय-सीमा का ध्यान रखना निवेशकों के लिए उपयोगी रहता है।"
        )
    elif "board meeting" in lower_all or "result" in lower_all or "financial" in lower_all:
        context_line = (
            "यह अपडेट निदेशक मंडल की बैठक, वित्तीय परिणामों या प्रमुख नीतिगत फैसलों से जुड़ा है, "
            "जो कंपनी के वित्तीय प्रदर्शन और आगामी योजनाओं को समझने में मदद करता है।"
        )
    else:
        context_line = (
            "यह अपडेट स्टॉक एक्सचेंज के लिस्टिंग नियमों के तहत नियामकीय पारदर्शिता बनाए रखने के लिए "
            "प्रस्तुत किया गया है और संबंधित कंपनी की सक्रिय कारोबारी गतिविधियों को दर्शाता है।"
        )

    action_line = (
        "विस्तृत शर्तों, पात्रता नियमों और आधिकारिक पुष्टि के लिए संबंधित स्टॉक एक्सचेंज पर उपलब्ध "
        "मूल फाइलिंग या दस्तावेज़ को अवश्य देखें।"
    )

    closing_line = (
        "निवेश या ट्रेडिंग से जुड़ा कोई भी फैसला लेने से पहले अपनी जोखिम क्षमता जांचें और "
        "अपने वित्तीय सलाहकार की सलाह अवश्य लें।"
    )

    detail_paragraph = (
        f"इस कंपनी से जुड़ी यह सूचना {body_hi}। "
        f"{context_line} {action_line} {closing_line}"
    )
    detail_paragraph = re.sub(r"\.\.+", ".", detail_paragraph)
    detail_paragraph = re.sub(r"\s+", " ", detail_paragraph).strip()
    return f"विस्तृत विवरण: {detail_paragraph}"


def clean_key(company: str, title: str, desc: str = "") -> str:
    """एक ही कंपनी की डुप्लिकेट या एक ही कोड वाली फ़ाइलिंग को रोकने के लिए मज़बूत की (key)।"""
    norm_company = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    norm_title = re.sub(r"\([^)]*\)", "", (title or "").lower())
    norm_desc = re.sub(r"\([^)]*\)", "", (desc or "").lower())
    body_part = re.sub(r"[^a-z0-9]", "", f"{norm_title[:45]}{norm_desc[:50]}")
    return f"{norm_company[:25]}|{body_part[:65]}"


def parse_exchange_datetime_ist(pub_date_raw: str):
    """
    RFC 2822 (pubDate), DD-MMM-YYYY HH:MM:SS, DD Mon YYYY तथा अन्य फ़ॉर्मैट्स को
    IST (Asia/Kolkata) aware datetime में बदलता है। खाली या अमान्य होने पर None लौटाता है।
    """
    if not pub_date_raw:
        return None

    text = " ".join(str(pub_date_raw).strip().split())
    if not text:
        return None

    # 1. RFC 2822 / RSS pubDate (जैसे 'Sat, 12 Dec 2026 05:53:46 GMT' या '+0530')
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            return dt.astimezone(IST)
    except Exception:
        pass

    # 2. ISO फ़ॉर्मैट (जैसे '2026-12-12T11:30:00+05:30' या '2026-12-12 11:30:00')
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except Exception:
        pass

    # 3. Exchange फ़ॉर्मैट्स (DD-MMM-YYYY HH:MM:SS, DD Mon YYYY आदि)
    cleaned = text
    for suffix in (" IST", " ist", " UTC", " utc"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break

    formats = (
        "%d-%b-%Y %H:%M:%S",      # 03-Nov-2026 10:29:23
        "%d-%b-%Y %H:%M",          # 03-Nov-2026 10:29
        "%d-%b-%Y",                # 03-Nov-2026
        "%d %b %Y %H:%M:%S",       # 12 Dec 2026 08:00:00
        "%d %b %Y %H:%M",          # 12 Dec 2026 08:00
        "%d %b %Y",                # 12 Dec 2026
        "%d %B %Y",                # 12 December 2026
        "%d-%B-%Y %H:%M:%S",       # 12-December-2026 08:00:00
        "%d-%B-%Y",                # 12-December-2026
        "%d/%m/%Y %H:%M:%S",       # 12/12/2026 08:00:00
        "%d/%m/%Y %H:%M",          # 12/12/2026 08:00
        "%d/%m/%Y",                # 12/12/2026
    )

    for fmt in formats:
        try:
            naive_dt = datetime.strptime(cleaned, fmt)
            return naive_dt.replace(tzinfo=IST)
        except ValueError:
            continue

    return None


def is_within_24h_window(pub_date_raw: str) -> bool:
    """
    केवल उन फ़ाइलिंग्स को True लौटाता है जिनकी IST datetime पिछले 24 घंटों
    (window_start_ist <= dt <= now_ist) के भीतर आती है।
    खाली या अपार्सेबल तारीख पर हमेशा False लौटाता है।
    """
    dt_ist = parse_exchange_datetime_ist(pub_date_raw)
    if dt_ist is None:
        return False
    return window_start_ist <= dt_ist <= now_ist


def is_equity_only(raw_title: str, raw_desc: str, company_en: str) -> bool:
    """केवल Equity स्टॉक्स को रखता है; Mutual Fund, NAV, FMP, Index, ETF, Debt/Bond आदि को बाहर करता है।"""
    combined = (
        f" {clean_text(raw_title).lower()} "
        f"{clean_text(raw_desc).lower()} "
        f"{clean_text(company_en).lower()} "
    )
    if any(term in combined for term in NON_EQUITY_SKIP_TERMS):
        return False
    if re.search(
        r"\b(nifty|sensex|etf|mutual\s*fund|index\s*fund|floating\s*interest|fund|bond|ncd|mf\s*-|nav)\b",
        combined,
    ):
        return False
    return True


def parse_rss_items(xml_bytes: bytes, exchange: str):
    parsed = []
    root = ET.fromstring(xml_bytes)
    for item in root.findall(".//item"):
        raw_title = clean_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        raw_desc = clean_text(item.findtext("description") or "")
        raw_pub_date = (item.findtext("pubDate") or "").strip()

        if not raw_title or not is_within_24h_window(raw_pub_date):
            continue

        parsed_dt_ist = parse_exchange_datetime_ist(raw_pub_date)
        formatted_pub_date = (
            parsed_dt_ist.strftime("%d %b %Y, %I:%M %p IST")
            if parsed_dt_ist is not None
            else raw_pub_date
        )

        company_en, trading_symbol = extract_company_and_symbol(raw_title, exchange)
        if not is_equity_only(raw_title, raw_desc, company_en):
            continue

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
            "published_at": formatted_pub_date,
            "source_url": link,
        })
    return parsed


def fetch_all_updates():
    start_ts = time.time()
    all_items = []
    seen_keys = set()
    seen_companies = set()

    # 1. BSE कॉर्पोरेट फ़ीड
    for url in BSE_RSS_URLS:
        try:
            resp = requests.get(url, headers=BASE_HEADERS, timeout=12)
            resp.raise_for_status()
            for entry in parse_rss_items(resp.content, "BSE"):
                key = clean_key(entry["company"], entry["_raw_title"], entry["_raw_desc"])
                comp_norm = re.sub(r"[^a-z0-9]", "", entry["company"].lower())
                if key not in seen_keys and comp_norm not in seen_companies:
                    seen_keys.add(key)
                    seen_companies.add(comp_norm)
                    all_items.append(entry)
            print(f"BSE fetched: {url} (total so far: {len(all_items)})")
        except Exception as e:
            print(f"BSE fetch warning ({url}): {e}")

    # 2. NSE सेशन कुकी और कॉर्पोरेट फ़ीड (रिट्री व स्पष्ट लॉग के साथ)
    nse_session = requests.Session()
    nse_headers = {
        **BASE_HEADERS,
        "Referer": "https://www.nseindia.com/",
        "Origin": "https://www.nseindia.com",
        "Cache-Control": "no-cache",
    }
    nse_session.headers.update(nse_headers)
    try:
        nse_session.get("https://www.nseindia.com", timeout=10)
        time.sleep(1.5)
    except Exception as e:
        print(f"NSE cookie warning: {e}")

    for url in NSE_RSS_URLS:
        fetched_ok = False
        for attempt in range(2):
            try:
                resp = nse_session.get(url, headers=nse_headers, timeout=15)
                resp.raise_for_status()
                nse_entries = parse_rss_items(resp.content, "NSE")
                print(f"NSE parsed from {url} (attempt {attempt + 1}): {len(nse_entries)} equity items")
                for entry in nse_entries:
                    key = clean_key(entry["company"], entry["_raw_title"], entry["_raw_desc"])
                    comp_norm = re.sub(r"[^a-z0-9]", "", entry["company"].lower())
                    if key not in seen_keys and comp_norm not in seen_companies:
                        seen_keys.add(key)
                        seen_companies.add(comp_norm)
                        all_items.append(entry)
                print(f"NSE fetched: {url} (total so far: {len(all_items)})")
                fetched_ok = True
                break
            except Exception as e:
                print(f"NSE fetch warning ({url}, attempt {attempt + 1}): {e}")
                time.sleep(1.5)
        if not fetched_ok:
            print(f"NSE feed unavailable in this run: {url}")

    # नए ऑर्डर्स को प्राथमिकता (ऊपर) दिखाने के लिए सॉर्ट करें
    all_items.sort(key=lambda x: 0 if x["tag"] == "New Order" else 1)
    selected = all_items[:MAX_TOTAL_ITEMS]

    print(f"Translating top {min(len(selected), MAX_TRANSLATE_ITEMS)} of {len(selected)} items to Hindi...")
    for idx, item in enumerate(selected, start=1):
        should_translate = idx <= MAX_TRANSLATE_ITEMS and (time.time() - start_ts) < 260
        raw_t = item.pop("_raw_title")
        raw_d = item.pop("_raw_desc")
        clean_t = clean_nse_raw_fields(raw_t)

        translated_title = translate_en_to_hi(clean_t) if should_translate else ""
        item["title"] = translated_title if translated_title else item["company"]
        item["summary"] = build_detailed_hindi_summary(
            raw_t,
            raw_d,
            item["tag"],
            should_translate,
        )
        item["id"] = idx

        if idx % 25 == 0 or idx == len(selected):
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