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
WINDOW_HOURS = 24
UPDATES_PATH = os.path.join("data", "updates.json")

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

BSE_HEADERS = {
    **BASE_HEADERS,
    "Referer": "https://www.bseindia.com/",
    "Origin": "https://www.bseindia.com",
    "Cache-Control": "no-cache",
}

# केवल Equity रखना है — Mutual Fund, NAV, FMP, Index, ETF, Debt/Bond/NCD/CP/Fund को बाहर रखें
NON_EQUITY_PHRASES = [
    "nav upload",
    "net asset value",
    "declaration of nav",
    "mf nav",
    "fixed maturity plan",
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
    "exchange traded fund",
    "bank nifty",
    "finnifty",
    "midcap select",
    "debenture",
    "non-convertible",
    "commercial paper",
    "redemption",
    "interest payment",
    "coupon",
    "asset management company",
    "asset management",
]

NON_EQUITY_WORD_REGEX = re.compile(
    r"\b(nav|fmp|etf|nifty|sensex|reit|invit|ncd|sgb|amc|index|fund|bond)\b",
    flags=re.IGNORECASE,
)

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


def get_now_ist() -> datetime:
    return datetime.now(IST)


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


def clean_key(exchange: str, company: str, title: str, desc: str = "", published_at: str = "") -> str:
    """एक ही फ़ाइलिंग के डुप्लिकेट को रोकने के लिए की (key); एक ही कंपनी के अलग-अलग अपडेट्स को सुरक्षित रखता है।"""
    norm_exch = re.sub(r"[^a-z0-9]", "", (exchange or "").lower())
    norm_company = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    norm_title = re.sub(r"\([^)]*\)", "", (title or "").lower())
    norm_desc = re.sub(r"\([^)]*\)", "", (desc or "").lower())
    norm_pub = re.sub(r"[^a-z0-9]", "", (published_at or "").lower())
    body_part = re.sub(r"[^a-z0-9]", "", f"{norm_title[:55]}{norm_desc[:60]}{norm_pub[:24]}")
    return f"{norm_exch[:6]}|{norm_company[:25]}|{body_part[:85]}"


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

    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            return dt.astimezone(IST)
    except Exception:
        pass

    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except Exception:
        pass

    cleaned = text
    for suffix in (" IST", " ist", " UTC", " utc"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break

    formats = (
        "%d-%b-%Y %H:%M:%S",
        "%d-%b-%Y %H:%M",
        "%d-%b-%Y",
        "%d %b %Y %H:%M:%S",
        "%d %b %Y %H:%M",
        "%d %b %Y",
        "%d %B %Y",
        "%d-%B-%Y %H:%M:%S",
        "%d-%B-%Y",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d %b %Y, %I:%M %p",
    )

    for fmt in formats:
        try:
            naive_dt = datetime.strptime(cleaned, fmt)
            return naive_dt.replace(tzinfo=IST)
        except ValueError:
            continue

    return None


def is_within_24h_window(dt_ist: datetime | None, window_start: datetime, now_dt: datetime) -> bool:
    if dt_ist is None:
        return False
    return window_start <= dt_ist <= now_dt


def is_equity_only(raw_title: str, raw_desc: str, company_en: str) -> bool:
    """केवल Equity स्टॉक्स को रखता है; Mutual Fund, NAV, FMP, Index, ETF, Debt/Bond आदि को बाहर करता है।"""
    combined = (
        f" {clean_text(raw_title).lower()} "
        f"{clean_text(raw_desc).lower()} "
        f"{clean_text(company_en).lower()} "
    )
    if any(term in combined for term in NON_EQUITY_PHRASES):
        return False
    if NON_EQUITY_WORD_REGEX.search(combined):
        return False
    return True


def fetch_xml_safe(
    url: str,
    session: requests.Session,
    headers: dict,
    label: str,
    attempts: int = 3,
    timeout: int = 15,
) -> bytes | None:
    """खाली या HTML रिस्पॉन्स तथा अस्थायी नेटवर्क एरर को सुरक्षित रूप से संभालता है।"""
    for attempt in range(1, attempts + 1):
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            content = resp.content or b""
            stripped_str = content.decode("utf-8", errors="ignore").lstrip()

            if not stripped_str:
                print(f"[{label}] Empty response (attempt {attempt}/{attempts}) for {url}")
            elif stripped_str.startswith("<!DOCTYPE html") or stripped_str.lower().startswith("<html"):
                print(f"[{label}] HTML/non-XML response (attempt {attempt}/{attempts}) for {url}: {stripped_str[:100]!r}")
            else:
                cleaned_str = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", stripped_str)
                cleaned_str = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", cleaned_str)
                ET.fromstring(cleaned_str.encode("utf-8"))
                return cleaned_str.encode("utf-8")
        except ET.ParseError as exc:
            print(f"[{label}] XML parse error (attempt {attempt}/{attempts}) for {url}: {exc}")
        except Exception as exc:
            print(f"[{label}] Request warning (attempt {attempt}/{attempts}) for {url}: {exc}")

        if attempt < attempts:
            time.sleep(1.5 * attempt)

    return None


def parse_rss_items(xml_bytes: bytes, exchange: str, window_start: datetime, now_dt: datetime):
    parsed = []
    skipped_non_equity = 0
    skipped_window_or_date = 0

    root = ET.fromstring(xml_bytes)
    raw_items = root.findall(".//item")

    for item in raw_items:
        raw_title = clean_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        raw_desc = clean_text(item.findtext("description") or "")
        raw_pub_date = (item.findtext("pubDate") or "").strip()

        if not raw_title:
            continue

        parsed_dt_ist = parse_exchange_datetime_ist(raw_pub_date)
        if not is_within_24h_window(parsed_dt_ist, window_start, now_dt):
            skipped_window_or_date += 1
            continue

        company_en, trading_symbol = extract_company_and_symbol(raw_title, exchange)
        if not is_equity_only(raw_title, raw_desc, company_en):
            skipped_non_equity += 1
            continue

        formatted_pub_date = (
            parsed_dt_ist.strftime("%d %b %Y, %I:%M %p IST")
            if parsed_dt_ist is not None
            else raw_pub_date
        )
        tag = classify_tag(raw_title, raw_desc)

        parsed.append({
            "exchange": exchange,
            "company": company_en,
            "trading_symbol": trading_symbol,
            "_raw_title": raw_title,
            "_raw_desc": raw_desc,
            "_dt_ist": parsed_dt_ist,
            "title": raw_title,
            "summary": raw_desc if raw_desc else raw_title,
            "tag": tag,
            "published_at": formatted_pub_date,
            "published_iso": parsed_dt_ist.isoformat() if parsed_dt_ist is not None else "",
            "source_url": link,
        })

    return parsed, len(raw_items), skipped_non_equity, skipped_window_or_date


def load_existing_24h_updates(window_start: datetime, now_dt: datetime) -> list[dict]:
    """पिछले रन के उन आइटम्स को लोड करता है जो अभी भी 24 घंटे की विंडो में हैं।"""
    if not os.path.exists(UPDATES_PATH):
        return []
    try:
        with open(UPDATES_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f)
        old_list = payload.get("updates", [])
        if not isinstance(old_list, list):
            return []

        retained = []
        for item in old_list:
            if not isinstance(item, dict):
                continue
            dt_ist = parse_exchange_datetime_ist(item.get("published_iso") or item.get("published_at") or "")
            if is_within_24h_window(dt_ist, window_start, now_dt):
                copy_item = dict(item)
                copy_item["_dt_ist"] = dt_ist
                copy_item["_raw_title"] = clean_text(copy_item.get("title") or "")
                copy_item["_raw_desc"] = clean_text(copy_item.get("summary") or "")
                retained.append(copy_item)
        return retained
    except Exception as exc:
        print(f"[History] Warning reading {UPDATES_PATH}: {exc}")
        return []


def fetch_all_updates(now_dt: datetime, window_start: datetime):
    start_ts = time.time()
    all_items = []
    seen_keys = set()

    # 0. पिछले 24 घंटों के सुरक्षित आइटम्स मर्ज करें
    existing_24h = load_existing_24h_updates(window_start, now_dt)
    for old_item in existing_24h:
        key = old_item.get("dedup_key") or clean_key(
            old_item.get("exchange", ""),
            old_item.get("company", ""),
            old_item.get("_raw_title", ""),
            old_item.get("_raw_desc", ""),
            old_item.get("published_at", ""),
        )
        if key not in seen_keys:
            seen_keys.add(key)
            old_item["dedup_key"] = key
            all_items.append(old_item)
    print(f"[Merge] Retained {len(all_items)} items from prior 24h window.")

    # 1. BSE कॉर्पोरेट फ़ीड (Referer + Retry + Diagnostic Log)
    bse_session = requests.Session()
    bse_session.headers.update(BSE_HEADERS)
    try:
        bse_session.get("https://www.bseindia.com/", timeout=15)
        time.sleep(1.0)
    except Exception as e:
        print(f"[BSE] Home warm-up warning: {e}")

    for url in BSE_RSS_URLS:
        xml_bytes = fetch_xml_safe(url, bse_session, BSE_HEADERS, "BSE", attempts=4, timeout=25)
        if not xml_bytes:
            print(f"[BSE] Feed empty/unavailable in this run (prior 24h items retained via merge): {url}")
            continue
        try:
            bse_entries, raw_cnt, skip_eq, skip_win = parse_rss_items(xml_bytes, "BSE", window_start, now_dt)
            added = 0
            for entry in bse_entries:
                key = clean_key(
                    entry["exchange"],
                    entry["company"],
                    entry["_raw_title"],
                    entry["_raw_desc"],
                    entry["published_at"],
                )
                if key not in seen_keys:
                    seen_keys.add(key)
                    entry["dedup_key"] = key
                    all_items.append(entry)
                    added += 1
            print(
                f"[BSE] Raw={raw_cnt} | Valid24hEq={len(bse_entries)} | Added={added} | "
                f"SkipNonEq={skip_eq} | SkipDate/24h={skip_win} | URL={url}"
            )
        except Exception as e:
            print(f"[BSE] Parse error ({url}): {e}")

    # 2. NSE सेशन कुकी और कॉर्पोरेट फ़ीड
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
        print(f"[NSE] Cookie warning: {e}")

    for url in NSE_RSS_URLS:
        xml_bytes = fetch_xml_safe(url, nse_session, nse_headers, "NSE", attempts=3, timeout=15)
        if not xml_bytes:
            print(f"[NSE] Feed unavailable/empty in this run: {url}")
            continue
        try:
            nse_entries, raw_cnt, skip_eq, skip_win = parse_rss_items(xml_bytes, "NSE", window_start, now_dt)
            added = 0
            for entry in nse_entries:
                key = clean_key(
                    entry["exchange"],
                    entry["company"],
                    entry["_raw_title"],
                    entry["_raw_desc"],
                    entry["published_at"],
                )
                if key not in seen_keys:
                    seen_keys.add(key)
                    entry["dedup_key"] = key
                    all_items.append(entry)
                    added += 1
            print(
                f"[NSE] Raw={raw_cnt} | Valid24hEq={len(nse_entries)} | Added={added} | "
                f"SkipNonEq={skip_eq} | SkipDate/24h={skip_win} | URL={url}"
            )
        except Exception as e:
            print(f"[NSE] Parse error ({url}): {e}")

    # नए ऑर्डर्स ऊपर, बाकी नवीनतम समय के अनुसार क्रमबद्ध
    all_items.sort(
        key=lambda x: (
            0 if x.get("tag") == "New Order" else 1,
            -(x["_dt_ist"].timestamp() if isinstance(x.get("_dt_ist"), datetime) else 0.0),
        )
    )
    selected = all_items[:MAX_TOTAL_ITEMS]

    print(f"Translating top {min(len(selected), MAX_TRANSLATE_ITEMS)} of {len(selected)} items to Hindi...")
    for idx, item in enumerate(selected, start=1):
        should_translate = idx <= MAX_TRANSLATE_ITEMS and (time.time() - start_ts) < 260
        raw_t = item.pop("_raw_title", clean_text(item.get("title") or ""))
        raw_d = item.pop("_raw_desc", clean_text(item.get("summary") or ""))
        item.pop("_dt_ist", None)

        # यदि पहले से हिंदी में अनुवादित और विस्तृत हो चुका है तो दोबारा अनावश्यक अनुवाद न करें
        already_translated = has_hindi(item.get("title") or "") and str(item.get("summary") or "").startswith("विस्तृत विवरण:")
        if not already_translated:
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
    now_dt = get_now_ist()
    window_start = now_dt - timedelta(hours=WINDOW_HOURS)

    old_updates = []
    if os.path.exists(UPDATES_PATH):
        try:
            with open(UPDATES_PATH, "r", encoding="utf-8") as f:
                old_payload = json.load(f)
                old_updates = old_payload.get("updates", [])
        except Exception:
            old_updates = []

    os.makedirs("data", exist_ok=True)
    updates = fetch_all_updates(now_dt, window_start)

    def normalize_for_diff(items: list[dict]) -> list[dict]:
        normed = []
        for row in items:
            if not isinstance(row, dict):
                continue
            copy_row = {k: v for k, v in row.items() if k != "id"}
            normed.append(copy_row)
        return normed

    updates_changed = normalize_for_diff(old_updates) != normalize_for_diff(updates)

    window_label = f"{window_start.strftime('%d %b, %I:%M %p')} से {now_dt.strftime('%d %b, %I:%M %p IST')}"

    payload = {
        "brand": "8AM Bazaar",
        "last_updated_ist": now_dt.strftime("%d %b %Y, %I:%M %p IST"),
        "coverage_window": window_label,
        "total_updates": len(updates),
        "updates_changed": updates_changed,
        "disclaimer": "यह डेटा केवल सूचना के उद्देश्य से है। यह किसी भी प्रकार की Buy/Sell या निवेश की सलाह नहीं है।",
        "updates": updates,
    }

    with open(UPDATES_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(
        f"8AM Bazaar updated with {len(payload['updates'])} items "
        f"({window_label}) | changed={updates_changed}"
    )


if __name__ == "__main__":
    main()