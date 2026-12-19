"""Daily news bot: AI, cybersecurity and finance -> Telegram (3 short messages)."""
import csv
import io
import os
import re
import time
from datetime import datetime, timedelta, timezone

import feedparser
import requests
import yfinance as yf
from google import genai

# ----------------------------------------------------------------------
# CONFIG - edit this part to customize the bot
# ----------------------------------------------------------------------
STOCKS = ["NVDA", "MSFT", "GOOGL", "AAPL", "AMZN", "META", "TSLA"]
STOCK_THRESHOLD = 5.0                          # % move in one trading day
CRYPTOS = ["bitcoin", "ethereum", "solana"]    # CoinGecko ids
CRYPTO_THRESHOLD = 7.0                         # % move in 24h
MAX_ITEMS = 5                                  # max news lines per message
WINDOW_HOURS = 24                              # news window (previous 9am -> 9am)

AI_FEEDS = [
    # Official / close-to-official sources first (so they are never cut by the item cap)
    "https://github.com/anthropics/claude-code/releases.atom",      # Claude Code releases
    "https://github.com/google-gemini/gemini-cli/releases.atom",    # Gemini CLI releases
    "https://blog.google/products/gemini/rss/",                     # Google Gemini blog
    "https://blog.google/technology/ai/rss/",                       # Google AI blog
    # Searches (last day only) for feature updates and official tutorials
    "https://news.google.com/rss/search?q=Claude+Anthropic+new+feature+OR+update+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
    "https://news.google.com/rss/search?q=Gemini+Google+new+feature+OR+update+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
    "https://news.google.com/rss/search?q=Anthropic+Claude+tutorial+OR+guide+OR+course+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
    "https://news.google.com/rss/search?q=Google+Gemini+tutorial+OR+guide+OR+course+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
]
SECURITY_FEEDS = [
    "https://feeds.feedburner.com/TheHackersNews",
    "https://www.bleepingcomputer.com/feed/",
    "https://krebsonsecurity.com/feed/",
    "https://www.darkreading.com/rss.xml",
    "https://www.cisa.gov/cybersecurity-advisories/all.xml",
]
FINANCE_FEEDS = [
    "https://feeds.bbci.co.uk/news/business/rss.xml",
    "https://www.cnbc.com/id/10000664/device/rss/rss.html",
    "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "https://cointelegraph.com/rss",
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    # Central banks (Google News search feeds, last day only)
    "https://news.google.com/rss/search?q=%22Federal+Reserve%22+interest+rate+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
    "https://news.google.com/rss/search?q=%22Bank+of+Japan%22+interest+rate+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
    "https://news.google.com/rss/search?q=PBOC+%22loan+prime+rate%22+when%3A1d&hl=en-US&gl=US&ceid=US%3Aen",
]

# ----------------------------------------------------------------------
# Setup
# ----------------------------------------------------------------------
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; DailyNewsBot/1.0)"}
FAILED_FEEDS = []

STYLE = f"""Write each item as ONE sentence (max 35 words) saying what happened AND why it
matters or what caused it, like this example:
"Bitcoin drops sharply as fears grow that AI-driven math advances could threaten its
encryption, while the US government urges key companies to migrate to post-quantum encryption."
Rules:
- Use ONLY the information given below. Never invent causes. If the cause is not in the
  information, write "cause unclear".
- At most {MAX_ITEMS} items, most important first. Start each line with "- " and end it with
  the source link in parentheses. No introduction, no closing remarks.
- Merge items that describe the same event.
- If nothing is truly significant, reply with exactly: NONE"""

RULES = {
    "AI": "ONLY two things count, and both must be about Claude (Anthropic: Claude app, Claude Code, "
          "API) or Gemini (Google: Gemini app, Gemini CLI, API, AI Studio): "
          "(1) feature updates, including SMALL tweaks, changes, new options, limits or pricing changes; "
          "(2) a tutorial, guide, course or video published OFFICIALLY by Anthropic or Google "
          "(say it is a tutorial and give the link). "
          "Ignore everything else: other AI companies and models, funding, opinion, rumors, "
          "third-party or unofficial tutorials, and generic AI news. "
          "Write each item as 'Claude: ...' or 'Gemini: ...'.",
    "Cybersecurity": "Significant = actively exploited vulnerabilities, major breaches, ransomware "
                     "against large organizations, critical advisories, major developments in "
                     "encryption or cryptography. Ignore vendor marketing and minor patches.",
    "Finance": "Significant = a central bank (Fed, Bank of Japan, PBoC) that CHANGED rates or clearly "
               "signaled a change, and events that move markets. Every price move listed under "
               "'Detected moves' MUST appear in your answer with its cause (from the items) or "
               "'cause unclear'. Ignore routine market commentary.",
}


# ----------------------------------------------------------------------
# Data collection
# ----------------------------------------------------------------------
def fetch_feed(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        return feedparser.parse(r.content).entries
    except Exception as e:
        FAILED_FEEDS.append(url)
        print(f"[feed failed] {url}: {e}")
        return []


def recent_items(urls, cutoff):
    seen, items = set(), []
    for url in urls:
        entries = fetch_feed(url)
        kept = 0
        for e in entries:
            t = e.get("published_parsed") or e.get("updated_parsed")
            if not t:
                continue
            if datetime(*t[:6], tzinfo=timezone.utc) < cutoff:
                continue
            title = e.get("title", "").strip()
            if not title or title.lower() in seen:
                continue
            seen.add(title.lower())
            summary = re.sub(r"<[^>]+>", " ", e.get("summary", ""))
            summary = re.sub(r"\s+", " ", summary).strip()[:250]
            items.append(f"- {title} | {summary} | {e.get('link', '')}")
            kept += 1
        print(f"[feed] {url[:70]}: {kept} recent of {len(entries)}")
    return items[:60]


def stock_moves():
    out = []
    for t in STOCKS:
        try:
            closes = yf.Ticker(t).history(period="5d")["Close"].dropna()
            chg = (closes.iloc[-1] / closes.iloc[-2] - 1) * 100
            if abs(chg) >= STOCK_THRESHOLD:
                out.append(f"{t} {chg:+.1f}% in the last trading day (close {closes.iloc[-1]:.2f})")
        except Exception as e:
            print(f"[stock failed] {t}: {e}")
    return out


def crypto_moves():
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": ",".join(CRYPTOS), "vs_currencies": "usd", "include_24hr_change": "true"},
            headers=HEADERS, timeout=20)
        r.raise_for_status()
        data = r.json()
        return [f"{c.capitalize()} {data[c]['usd_24h_change']:+.1f}% in 24h (price ${data[c]['usd']:,.0f})"
                for c in CRYPTOS
                if c in data and abs(data[c]["usd_24h_change"]) >= CRYPTO_THRESHOLD]
    except Exception as e:
        print(f"[crypto failed] {e}")
        return []


def fed_change():
    """US Fed funds target (upper bound) from FRED's public CSV: no API key needed."""
    try:
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFEDTARU",
                         headers=HEADERS, timeout=20)
        r.raise_for_status()
        rows = list(csv.reader(io.StringIO(r.text)))[1:]
        vals = [(d, float(v)) for d, v in rows if v not in (".", "")]
        (_, prev), (last_date, last) = vals[-2], vals[-1]
        recent = datetime.strptime(last_date, "%Y-%m-%d") >= datetime.now() - timedelta(days=3)
        if last != prev and recent:
            return [f"US Fed target rate (upper bound) changed from {prev}% to {last}% on {last_date}"]
    except Exception as e:
        print(f"[fred failed] {e}")
    return []


# ----------------------------------------------------------------------
# LLM + Telegram
# ----------------------------------------------------------------------
def ask_llm(prompt):
    last = None
    for attempt in range(3):
        try:
            text = (client.models.generate_content(model=GEMINI_MODEL, contents=prompt).text or "").strip()
            if text:
                return text
            last = RuntimeError("empty response from model")
        except Exception as e:
            last = e
        time.sleep(20 * (attempt + 1))
    raise last


def send(text):
    for i in range(0, len(text), 4000):
        r = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text[i:i + 4000], "disable_web_page_preview": True},
            timeout=20)
        r.raise_for_status()


def run_section(title, category, feeds, cutoff, facts=None):
    FAILED_FEEDS.clear()
    items = recent_items(feeds, cutoff)
    facts = facts or []
    if not items and not facts:
        if FAILED_FEEDS:   # do not claim "nothing" when we simply could not read the sources
            return f"{title}\n\n⚠️ Could not read {len(FAILED_FEEDS)} source(s) today, so no verdict."
        return f"{title}\n\nNothing relevant."
    prompt = (f"You are a news editor. Category: {category}.\n{RULES[category]}\n\n{STYLE}\n\n"
              f"Detected moves:\n{chr(10).join('- ' + f for f in facts) or 'none'}\n\n"
              f"Items from the last {WINDOW_HOURS} hours (title | summary | link):\n"
              + "\n".join(items))
    answer = ask_llm(prompt)
    if answer.strip().strip(".").upper() == "NONE":
        return f"{title}\n\nNothing relevant."
    return f"{title}\n\n{answer}"


def main():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=WINDOW_HOURS)
    day = datetime.now(timezone(timedelta(hours=-4))).strftime("%a %d %b")  # Dominican time

    sections = [
        (f"🤖 AI - {day}", "AI", AI_FEEDS, None),
        (f"🔒 Cybersecurity - {day}", "Cybersecurity", SECURITY_FEEDS, None),
        (f"💰 Finance - {day}", "Finance", FINANCE_FEEDS,
         stock_moves() + crypto_moves() + fed_change()),
    ]
    for title, category, feeds, facts in sections:
        try:
            send(run_section(title, category, feeds, cutoff, facts))
        except Exception as e:
            print(f"[section failed] {category}: {e}")
            send(f"{title}\n\n⚠️ Error while building this section: {type(e).__name__}")
        time.sleep(2)


if __name__ == "__main__":
    main()
