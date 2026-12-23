#!/usr/bin/env python3
"""Sync Kim Wannachar's Medium posts into this site as local article pages.

For every post in the Medium RSS feed this script:
  1. creates/refreshes /articles/<slug>/index.html with the full Thai
     content (site theme, per-article title/description/OG tags),
  2. downloads the post's images next to the page so the site owns them,
  3. writes /articles/<slug>/meta.json used to build the homepage list
     and the RSS feed,
  4. rewrites the article cards between the MEDIUM-ARTICLES markers in
     index.html to link to the local pages,
  5. regenerates /feed.xml from every article's meta.json (including
     articles imported manually, e.g. ones older than the RSS window).

Curated Thai excerpts/tags/slugs live in data/medium-overrides.json,
keyed by the Medium URL slug.
"""
import html
import json
import re
import sys
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime, format_datetime
from pathlib import Path
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"
ARTICLES_DIR = ROOT / "articles"
ARTICLES_INDEX = ARTICLES_DIR / "index.html"
FEED_PATH = ROOT / "feed.xml"
OVERRIDES_PATH = ROOT / "data" / "medium-overrides.json"
SERIES_PATH = ROOT / "data" / "series.json"
SERIES_DIR = ROOT / "series"
# Thai prose reads at roughly this many characters a minute (spaces excluded).
READ_CHARS_PER_MIN = 800

SITE = "https://www.wannachar.com"
FEED_URL = "https://medium.com/feed/@kimwannachar."
# How many of the newest articles the homepage teases before linking on
# to the full /articles/ index.
HOME_LATEST = 6
START_MARKER = "<!-- MEDIUM-ARTICLES:START -->"
END_MARKER = "<!-- MEDIUM-ARTICLES:END -->"
COUNT_START = "<!-- ARTICLE-COUNT:START -->"
COUNT_END = "<!-- ARTICLE-COUNT:END -->"
IDX_START_MARKER = "<!-- ARTICLES-INDEX:START -->"
IDX_END_MARKER = "<!-- ARTICLES-INDEX:END -->"
IDX_COUNT_START = "<!-- INDEX-COUNT:START -->"
IDX_COUNT_END = "<!-- INDEX-COUNT:END -->"

TH_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
             "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]

# Three threads: ระบบ (systems/tech), คน (people/leadership/psychology),
# ชีวิต (life/wellbeing/hobbies). Checked sys → life → คน; default คน.
SYS_KEYWORDS = ["system-design", "system design", "backend", "engineering",
                "architecture", "software", "frugal-ai", "frugal ai", "devops",
                "database", "distributed", "kafka", "pub/sub", "pub sub",
                "regression", "testing", "pci", "dss", "helm", "user story",
                "race condition", "audit", "resilient", "api", "bff",
                "prioritization", "prioritis", "prioritiz"]
# "life" thread: wellbeing, hobbies, personal habits, lifestyle reflections
LIFE_KEYWORDS = ["wine", "ไวน์", "sleep", "นอน", "run", "วิ่ง", "dopamine",
                 "โดพามีน", "focus", "จดจ่อ", "bujo", "bullet journal",
                 "disneyland", "habit", "นิสัย", "satir", "ซาเทียร์",
                 "อาหารใจ", "อ่อนแอ", "trance", "ภวังค์", "read out loud",
                 "5step", "gen alpha"]
# "mind" thread: psychology, leadership, people, communication, self-development
MIND_KEYWORDS = ["psycholog", "จิตวิทยา", "leadership", "leader", "coach",
                  "personality", "self", "maslow", "team", "johari", "motivation",
                  "behavior", "belief", "mind", "feedback", "นินทา", "empathy",
                  "nvc", "กรุณา", "kindness", "lie", "harassment", "สติ", "mindful",
                  "หนังสือ", "book", "review", "รีวิว", "reflect", "facilitat",
                  "capacity", "รับผิดชอบ", "impress", "leading change"]

UA = {"User-Agent": "Mozilla/5.0"}


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def parse_items(xml_text: str):
    items = []
    for raw in xml_text.split("<item>")[1:]:
        body = raw.split("</item>")[0]

        def grab(pattern, default=""):
            m = re.search(pattern, body, re.S)
            return m.group(1) if m else default

        title = html.unescape(grab(r"<title><!\[CDATA\[(.*?)\]\]></title>"))
        link = grab(r"<link>(.*?)</link>").split("?")[0].strip()
        pub_raw = grab(r"<pubDate>(.*?)</pubDate>")
        categories = re.findall(r"<category><!\[CDATA\[(.*?)\]\]></category>", body)
        content = grab(r"<content:encoded><!\[CDATA\[(.*?)\]\]></content:encoded>")
        if link:
            items.append({
                "title": title,
                "link": link,
                "pub_raw": pub_raw,
                "categories": categories,
                "content": content,
            })
    return items


def excerpt_from_content(content_html: str, limit: int = 140) -> str:
    text = re.sub(r"<figure>.*?</figure>", " ", content_html, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def classify(categories, title):
    hay = " ".join(categories + [title]).lower()
    if any(k in hay for k in SYS_KEYWORDS):
        return "sys", "ระบบ"
    if any(k in hay for k in LIFE_KEYWORDS):
        return "life", "ชีวิต"
    if any(k in hay for k in MIND_KEYWORDS):
        return "mind", "คน"
    return "mind", "คน"


def thai_date(pub_raw: str) -> str:
    dt = parsedate_to_datetime(pub_raw)
    return f"{TH_MONTHS[dt.month - 1]} {dt.year}"


def medium_slug(link: str) -> str:
    return link.rstrip("/").rsplit("/", 1)[-1]


def derive_slug(link: str, override) -> str:
    if override and override.get("slug"):
        return override["slug"]
    raw = unquote(medium_slug(link))
    raw = re.sub(r"-[0-9a-f]{8,}$", "", raw)  # drop Medium's trailing hash
    tokens = re.findall(r"[a-z0-9]+", raw.lower())
    slug = "-".join(tokens)
    if not slug:
        raise ValueError(f"cannot derive slug from {link}")
    return slug


def download_images(content_html: str, article_dir: Path):
    """Download every <img> into the article dir; rewrite srcs to local files."""
    # Medium appends an invisible view-tracking pixel — drop it.
    content_html = re.sub(r'<img[^>]+src="https://medium\.com/_/stat[^"]*"[^>]*>', "", content_html)
    srcs = re.findall(r'<img[^>]+src="([^"]+)"', content_html)
    for n, src in enumerate(dict.fromkeys(srcs), start=1):
        ext = Path(src.split("?")[0]).suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
            ext = ".png"
        local = article_dir / f"img-{n}{ext}"
        if not local.exists():
            try:
                req = urllib.request.Request(src, headers=UA)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    local.write_bytes(resp.read())
            except Exception as e:  # keep remote URL if download fails
                print(f"  warn: could not download {src}: {e}", file=sys.stderr)
                continue
        content_html = content_html.replace(src, local.name)
    return content_html


ARTICLE_CSS = """
  :root{
    --paper:#FDF9FA;--pink:#F4D6E0;--pink-soft:#FAEBF0;--pink-deep:#DFA8BC;
    --navy:#22304E;--navy-soft:#5D6A85;--navy-deep:#16213A;--line:#EDDFE4;--max:720px;
  }
  *{margin:0;padding:0;box-sizing:border-box}
  body{font-family:'Anuphan',sans-serif;background:var(--paper);color:var(--navy);line-height:1.85}
  a{color:inherit}
  .wrap{max-width:var(--max);margin:0 auto;padding:0 24px}
  nav{position:sticky;top:0;z-index:10;background:rgba(253,249,250,.92);
    backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
  .nav-inner{display:flex;align-items:center;justify-content:space-between;height:64px}
  .logo{font-family:'Trirong',serif;font-size:1.12rem;font-weight:500;
    letter-spacing:.06em;text-decoration:none}
  .logo span{color:var(--pink-deep)}
  .back{font-size:.9rem;color:var(--navy-soft);text-decoration:none}
  .back:hover{color:var(--navy-deep);text-decoration:underline}
  main{padding:64px 0 80px}
  .a-head{margin-bottom:40px}
  .a-tag{font-size:.7rem;font-weight:600;letter-spacing:.18em;text-transform:uppercase;
    color:var(--navy-soft)}
  .a-tag.mind{color:#B0728C}
  .a-tag.life{color:#4F7A5E}
  h1{font-family:'Trirong',serif;font-size:clamp(1.6rem,4.4vw,2.3rem);line-height:1.55;
    font-weight:400;color:var(--navy-deep);margin:12px 0 14px}
  .a-meta{font-family:'Trirong',serif;font-style:italic;font-size:.9rem;color:var(--navy-soft)}
  .content{margin-top:8px}
  .content p{margin:20px 0}
  .content h3,.content h4{font-family:'Trirong',serif;font-weight:500;
    color:var(--navy-deep);margin:36px 0 6px;line-height:1.6}
  .content h3{font-size:1.35rem}
  .content h4{font-size:1.12rem}
  .content ul,.content ol{margin:20px 0;padding-left:26px}
  .content li{margin:8px 0}
  .content figure{margin:32px 0}
  .content img{max-width:100%;height:auto;display:block;margin:0 auto}
  .content figcaption{text-align:center;font-size:.82rem;color:var(--navy-soft);
    margin-top:10px;font-style:italic}
  .content blockquote{border-left:3px solid var(--pink-deep);background:var(--pink-soft);
    padding:16px 22px;margin:28px 0;color:var(--navy-deep)}
  .content pre{background:var(--navy-deep);color:#EFE6EA;padding:18px 20px;
    overflow-x:auto;font-size:.85rem;line-height:1.6;margin:24px 0}
  .content code{font-family:ui-monospace,Menlo,monospace}
  .content a{color:var(--navy-deep);text-decoration:underline;
    text-decoration-color:var(--pink-deep);text-underline-offset:3px}
  .content hr{border:0;border-top:1px solid var(--line);margin:36px 0}
  .a-foot{margin-top:56px;padding-top:24px;border-top:1px solid var(--line);
    font-size:.88rem;color:var(--navy-soft)}
  .a-foot a{color:var(--navy-deep)}
  .a-journal{display:flex;gap:14px;align-items:flex-start;margin-top:48px;padding:22px 24px;border:1px solid var(--line);background:#fff;font-size:.95rem;color:var(--navy-soft);line-height:1.75}
  .a-journal-mark{color:#B8955A;letter-spacing:.3em;white-space:nowrap;padding-top:2px}
  .a-journal b{color:var(--navy-deep);font-weight:500}
  .a-journal a{color:var(--navy-deep);text-decoration:underline;text-decoration-color:#B8955A;text-underline-offset:3px}
  .a-end{margin-top:40px;font-size:.95rem;color:var(--navy-soft);line-height:1.8}
  .a-end p{margin:0 0 14px}
  .a-end a,.a-end button{color:var(--navy-deep);text-decoration:underline;
    text-decoration-color:var(--pink-deep);text-underline-offset:3px}
  .a-end button{font:inherit;background:none;border:0;padding:0;cursor:pointer}
  .a-label{font-family:'Trirong',serif;font-style:italic;color:var(--navy-soft);margin-right:6px}
  .a-share a,.a-share button{margin:0 4px}
  .a-author{display:flex;gap:16px;align-items:flex-start;margin-top:36px;padding-top:24px;
    border-top:1px solid var(--line)}
  .a-author img{width:56px;height:56px;border-radius:50%;object-fit:cover;flex:none}
  .a-author b{color:var(--navy-deep);font-weight:500}
  .a-next{margin-top:32px;padding-top:20px;border-top:1px solid var(--line)}
  .a-next ul{list-style:none;margin:6px 0 0;padding:0}
  .a-next li{margin:6px 0}
  .a-next a{text-decoration:none;font-family:'Trirong',serif;font-size:1.05rem}
  .a-next a:hover{text-decoration:underline;text-decoration-color:var(--pink-deep)}
  .a-next small{color:var(--navy-soft);margin-left:6px}
  footer{border-top:1px solid var(--line);padding:36px 0;background:var(--navy-deep);color:#EFE6EA}
  .foot-inner{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;font-size:.85rem}
  .foot-links{display:flex;gap:18px;flex-wrap:wrap}
  .foot-inner a{color:#EFE6EA;text-decoration:none}
  .foot-inner a:hover{text-decoration:underline;color:var(--pink)}
"""


EMAIL = "kimwannachar@gmail.com"
SUBSCRIBE_URL = (f"mailto:{EMAIL}?subject="
                 + quote("สมัครรับจดหมายจากวรรณชา")
                 + "&body=" + quote("อยากรับบทความใหม่ทางอีเมลค่ะ/ครับ"))
# Visitor stats (GoatCounter, no cookies). Account code: kimwannachar.
ANALYTICS = ('<script data-goatcounter="https://kimwannachar.goatcounter.com/count" '
             'async src="//gc.zgo.at/count.js"></script>')
# Shows GoatCounter's view count wherever an element has data-views="<path>".
# Needs "Allow adding visitor counts on your website" in GoatCounter settings;
# if it is off (or the page has no views yet) the element stays hidden.
VIEWS_SCRIPT = """<script>
document.querySelectorAll('[data-views]').forEach(function(el){
  var path = el.dataset.views || location.pathname;
  fetch('https://kimwannachar.goatcounter.com/counter/' + encodeURIComponent(path) + '.json')
    .then(function(r){ return r.ok ? r.json() : null })
    .then(function(d){ if(d && d.count){ el.querySelector('[data-n]').textContent = d.count; el.hidden = false } })
    .catch(function(){});
});
</script>"""
CONTENT_START = "<!-- CONTENT:START -->"
CONTENT_END = "<!-- CONTENT:END -->"

SITE_FOOTER = f'''<footer>
  <div class="wrap foot-inner">
    <div class="foot-links">
      <a href="https://medium.com/@kimwannachar." target="_blank" rel="noopener">Medium</a>
      <a href="https://www.facebook.com/wannachar.sujindawat" target="_blank" rel="noopener">Facebook</a>
      <a href="https://www.threads.com/@kimwannachar?hl=th" target="_blank" rel="noopener">Threads</a>
      <a href="https://www.linkedin.com/in/kimwannachar/" target="_blank" rel="noopener">LinkedIn</a>
      <a href="mailto:{EMAIL}">Email</a>
      <a href="/feed.xml">RSS</a>
    </div>
    <a href="/">© 2026 Kim Wannachar · wannachar.com</a>
  </div>
</footer>'''

COPY_SCRIPT = """<script>
document.querySelectorAll('[data-copy]').forEach(function(b){
  b.addEventListener('click',function(){
    var done=function(){b.textContent='คัดลอกแล้ว';setTimeout(function(){b.textContent='คัดลอกลิงก์'},2000)};
    if(navigator.clipboard){navigator.clipboard.writeText(b.dataset.copy).then(done)}
    else{window.prompt('คัดลอกลิงก์นี้',b.dataset.copy)}
  });
});
</script>"""


def load_series():
    """Series definitions (data/series.json), articles listed in reading order."""
    if not SERIES_PATH.exists():
        return []
    return json.loads(SERIES_PATH.read_text(encoding="utf-8"))


def reading_minutes(content_html: str) -> int:
    text = re.sub(r"<figure>.*?</figure>", " ", content_html, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    chars = len(re.sub(r"\s+", "", text))
    return max(1, round(chars / READ_CHARS_PER_MIN))


def read_label(meta) -> str:
    return f" · อ่าน {meta['read_min']} นาที" if meta.get("read_min") else ""


def pick_next(meta, all_metas, n=2):
    """Up to n articles to read next: series neighbours first, then the
    closest articles (by date) in the same thread."""
    others = [m for m in all_metas if m["slug"] != meta["slug"]]
    picks = []
    by_slug = {m["slug"]: m for m in all_metas}
    for s in load_series():
        if meta["slug"] in s["articles"]:
            series = [by_slug[x] for x in s["articles"] if x in by_slug]
            i = [m["slug"] for m in series].index(meta["slug"])
            if i + 1 < len(series):
                picks.append((series[i + 1], "ตอนถัดไป"))
            if i > 0:
                picks.append((series[i - 1], "ตอนก่อนหน้า"))
    taken = {meta["slug"]} | {m["slug"] for m, _ in picks}
    same = [m for m in others if m["swatch"] == meta["swatch"] and m["slug"] not in taken]
    same.sort(key=lambda m: abs(datetime.fromisoformat(m["pub_iso"])
                                 - datetime.fromisoformat(meta["pub_iso"])))
    picks += [(m, "") for m in same]
    return picks[:n]


def render_extras(meta, all_metas):
    """Reader-connection block under every article: reply, share, author,
    read next."""
    esc = lambda s: html.escape(s, quote=False)
    esc_attr = lambda s: html.escape(s, quote=True)
    url = f"{SITE}/articles/{meta['slug']}/"
    u = quote(url, safe="")
    reply = f"mailto:{EMAIL}?subject=" + quote("เรื่อง " + meta["title"])
    share = [
        ("LINE", f"https://social-plugins.line.me/lineit/share?url={u}"),
        ("Facebook", f"https://www.facebook.com/sharer/sharer.php?u={u}"),
        ("Threads", "https://www.threads.net/intent/post?text="
                    + quote(f"{meta['title']} {url}", safe="")),
    ]
    share_html = " · ".join(
        f'<a href="{esc_attr(h)}" target="_blank" rel="noopener">{n}</a>' for n, h in share)
    nxt = pick_next(meta, all_metas)
    next_html = ""
    if nxt:
        items = "\n".join(
            f'        <li><a href="/articles/{m["slug"]}/">{esc(m["title"])}</a>'
            + (f"<small>{label}</small>" if label else "") + "</li>"
            for m, label in nxt)
        next_html = f'''
    <div class="a-next">
      <span class="a-label">อ่านต่อ</span>
      <ul>
{items}
      </ul>
    </div>'''
    return f'''    <section class="a-end" aria-label="หลังอ่านจบ">
      <p>ถ้าเรื่องนี้ตรงกับประสบการณ์ของคุณ หรือคุณเห็นต่าง <a href="{esc_attr(reply)}">ตอบกลับทางอีเมล</a>ได้เลยค่ะ ฉันอ่านทุกฉบับ</p>
      <p class="a-share"><span class="a-label">แชร์</span>{share_html} · <button type="button" data-copy="{esc_attr(url)}">คัดลอกลิงก์</button></p>
      <div class="a-author">
        <img src="/kim-avatar.png" alt="" width="56" height="56" loading="lazy">
        <p><b>วรรณชา</b> IT Platform Lead ที่ทำระบบมากว่า 20 ปี เขียนเรื่องระบบ คน และชีวิต<br>
        <a href="{esc_attr(SUBSCRIBE_URL)}">รับบทความใหม่ทางอีเมล</a> · <a href="https://www.threads.com/@kimwannachar?hl=th" target="_blank" rel="noopener">Threads</a> · <a href="https://www.linkedin.com/in/kimwannachar/" target="_blank" rel="noopener">LinkedIn</a> · <a href="/feed.xml">RSS</a></p>
      </div>{next_html}
    </section>'''


JOURNAL_PROMO = '''    <aside class="a-journal">
      <span class="a-journal-mark">☼ ☾</span>
      <div><b>Morning &amp; Night</b> — สมุดบันทึกวันละสองบรรทัด ที่ฉันทำขึ้นเพื่อให้คุณเห็น ‘คุณ’ ชัดขึ้น <a href="/journal/">ดูข้างในเล่ม →</a></div>
    </aside>'''


def render_article_page(meta, content_html, extras_html=""):
    esc = lambda s: html.escape(s, quote=False)
    esc_attr = lambda s: html.escape(s, quote=True)
    og_image = (f"{SITE}/articles/{meta['slug']}/{meta['image']}"
                if meta.get("image") else f"{SITE}/kim-avatar.png")
    tag_class = {"mind": "a-tag mind", "life": "a-tag life"}.get(meta["swatch"], "a-tag")
    # Medium-sourced articles credit Medium as the first home; site-first
    # articles (published on wannachar.com first) just offer Medium as a
    # place to also read the piece. No medium_url → no footer link.
    if meta.get("medium_url"):
        foot_label = ("อ่านบน" if meta.get("site_first")
                      else "บทความนี้เผยแพร่ครั้งแรกบน")
        foot_html = f'''    <div class="a-foot">
      {foot_label} <a href="{esc_attr(meta["medium_url"])}" target="_blank" rel="noopener">Medium</a>
    </div>'''
    else:
        foot_html = ""
    # Morning & Night journal — only under คน/ชีวิต pieces, where it belongs.
    promo_html = JOURNAL_PROMO if meta["swatch"] in ("mind", "life") else ""
    return f'''<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(meta["title"])} — Kim Wannachar</title>
<meta name="description" content="{esc_attr(meta["desc"])}">
<meta property="og:title" content="{esc_attr(meta["title"])}">
<meta property="og:description" content="{esc_attr(meta["desc"])}">
<meta property="og:image" content="{esc_attr(og_image)}">
<meta property="og:url" content="{SITE}/articles/{meta["slug"]}/">
<meta property="og:type" content="article">
<meta property="og:locale" content="th_TH">
<link rel="canonical" href="{SITE}/articles/{meta["slug"]}/">
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="alternate" type="application/rss+xml" title="Kim Wannachar" href="/feed.xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Trirong:ital,wght@0,300;0,400;0,500;1,300&family=Anuphan:wght@300;400;500;600&display=swap" rel="stylesheet">
<style>{ARTICLE_CSS}</style>
</head>
<body>

<nav>
  <div class="wrap nav-inner">
    <a class="logo" href="/">Kim <span>Wannachar</span></a>
    <a class="back" href="/articles/">← บทความทั้งหมด</a>
  </div>
</nav>

<main>
  <article class="wrap">
    <div class="a-head">
      <span class="{tag_class}">{esc(meta["tag"])}</span>
      <h1>{esc(meta["title"])}</h1>
      <div class="a-meta">{meta["date_th"]}{read_label(meta)}<span data-views="/articles/{meta["slug"]}/" hidden> · ผู้อ่าน <span data-n></span> คน</span></div>
    </div>
    <div class="content">
{CONTENT_START}
{content_html}
{CONTENT_END}
    </div>
{foot_html}
{extras_html}
{promo_html}
  </article>
</main>

{SITE_FOOTER}
{COPY_SCRIPT if extras_html else ""}
{VIEWS_SCRIPT}
{ANALYTICS}
</body>
</html>
'''


def render_card(meta):
    esc = lambda s: html.escape(s, quote=False)
    pop_html = '<span class="pop">👏 ยอดนิยม</span>' if meta.get("popular") else ''
    return f'''    <article class="article">
      <div class="swatch sw-{meta["swatch"]}" aria-hidden="true"></div>
      <div>
        <h3><a href="/articles/{meta["slug"]}/">{esc(meta["title"])}</a>{pop_html}</h3>
        <p>{esc(meta["desc"])}</p>
        <span class="tag tag-{meta["swatch"]}">{esc(meta["tag"])}</span>
      </div>
      <span class="meta">{meta["date_th"]}{read_label(meta)}</span>
    </article>'''


def render_row(meta):
    """One compact line for the full /articles/ index: colour dot, title, date."""
    esc = lambda s: html.escape(s, quote=False)
    pop_html = ' <span class="idx-pop" title="ยอดนิยม">👏</span>' if meta.get("popular") else ''
    return f'''    <div class="idx-row" data-thread="{meta["swatch"]}">
      <span class="idx-dot dot-{meta["swatch"]}" aria-hidden="true"></span>
      <a href="/articles/{meta["slug"]}/">{esc(meta["title"])}{pop_html}</a>
      <span class="idx-date">{meta["date_th"]}</span>
    </div>'''


def write_indexes(all_metas):
    """Rewrite the homepage teaser (latest N) and the full /articles/ index."""
    total = len(all_metas)

    # Homepage: only the newest HOME_LATEST cards, then a link to the full list.
    html_text = INDEX.read_text(encoding="utf-8")
    if START_MARKER not in html_text or END_MARKER not in html_text:
        print("Markers not found in index.html", file=sys.stderr)
        sys.exit(1)
    home_section = "\n\n".join(render_card(m) for m in all_metas[:HOME_LATEST])
    pattern = re.compile(re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER), re.S)
    html_text = pattern.sub(f"{START_MARKER}\n{home_section}\n    {END_MARKER}", html_text)
    count_pattern = re.compile(re.escape(COUNT_START) + r".*?" + re.escape(COUNT_END), re.S)
    html_text = count_pattern.sub(f"{COUNT_START}{total}{COUNT_END}", html_text)
    INDEX.write_text(html_text, encoding="utf-8")

    # /articles/ : every article, newest first, as compact rows.
    idx_text = ARTICLES_INDEX.read_text(encoding="utf-8")
    if IDX_START_MARKER not in idx_text or IDX_END_MARKER not in idx_text:
        print("Markers not found in articles/index.html", file=sys.stderr)
        sys.exit(1)
    idx_section = "\n".join(render_row(m) for m in all_metas)
    idx_pattern = re.compile(re.escape(IDX_START_MARKER) + r".*?" + re.escape(IDX_END_MARKER), re.S)
    idx_text = idx_pattern.sub(f"{IDX_START_MARKER}\n{idx_section}\n    {IDX_END_MARKER}", idx_text)
    idx_count_pattern = re.compile(re.escape(IDX_COUNT_START) + r".*?" + re.escape(IDX_COUNT_END), re.S)
    idx_text = idx_count_pattern.sub(f"{IDX_COUNT_START}{total}{IDX_COUNT_END}", idx_text)
    ARTICLES_INDEX.write_text(idx_text, encoding="utf-8")


def build_feed():
    metas = []
    for meta_file in ARTICLES_DIR.glob("*/meta.json"):
        metas.append(json.loads(meta_file.read_text(encoding="utf-8")))
    metas.sort(key=lambda m: m["pub_iso"], reverse=True)
    items = []
    for m in metas:
        pub = format_datetime(parsedate_to_datetime(m["pub_raw"]))
        items.append(f"""    <item>
      <title><![CDATA[{m['title']}]]></title>
      <link>{SITE}/articles/{m['slug']}/</link>
      <guid isPermaLink="true">{SITE}/articles/{m['slug']}/</guid>
      <description><![CDATA[{m['desc']}]]></description>
      <pubDate>{pub}</pubDate>
    </item>""")
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>Kim Wannachar — คน ระบบ และสิ่งที่ไม่เคยเปลี่ยน</title>
    <link>{SITE}/</link>
    <description>บันทึกจากสองโลกของคนสร้างระบบมา 20 ปี — โลกของระบบ และโลกของคน</description>
    <language>th</language>
    <atom:link href="{SITE}/feed.xml" rel="self" type="application/rss+xml"/>
{chr(10).join(items)}
  </channel>
</rss>
"""
    FEED_PATH.write_text(feed, encoding="utf-8")
    return len(metas)


def extract_content(page_html: str) -> str:
    """Pull the article body back out of a rendered page."""
    if CONTENT_START in page_html:
        return page_html.split(CONTENT_START, 1)[1].split(CONTENT_END, 1)[0].strip("\n")
    # Pages rendered before the CONTENT markers existed: the body runs from
    # <div class="content"> to the </div> just before the Medium credit,
    # the journal promo, or the end of the article.
    body = page_html.split('<div class="content">\n', 1)[1]
    body = body.split("\n  </article>", 1)[0]
    body = re.split(r'\n    </div>(?:\n    <div class="a-foot">|\n    <aside class="a-journal">|\s*$)', body, maxsplit=1)[0]
    return body


def refresh_article_pages(all_metas):
    """Re-render every article page from its meta.json + stored body so the
    template (reader block, read-next links, footer) stays current on all
    pages, not only the ones still in the Medium RSS window."""
    for meta in all_metas:
        page = ARTICLES_DIR / meta["slug"] / "index.html"
        if not page.exists():
            continue
        content_html = extract_content(page.read_text(encoding="utf-8"))
        meta["read_min"] = reading_minutes(content_html)
        page.write_text(render_article_page(meta, content_html,
                                            render_extras(meta, all_metas)),
                        encoding="utf-8")


def render_series_page(series, all_metas):
    esc = lambda s: html.escape(s, quote=False)
    esc_attr = lambda s: html.escape(s, quote=True)
    by_slug = {m["slug"]: m for m in all_metas}
    parts = [by_slug[x] for x in series["articles"] if x in by_slug]
    rows = "\n".join(
        f'''      <li><span class="ep">ตอนที่ {i}</span>
        <a href="/articles/{m["slug"]}/">{esc(m["title"])}</a>
        <p>{esc(m["desc"])}</p>
        <span class="a-meta">{m["date_th"]}{read_label(m)}</span></li>'''
        for i, m in enumerate(parts, start=1))
    url = f"{SITE}/series/{series['slug']}/"
    return f'''<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(series["name"])} — ซีรีส์ — Kim Wannachar</title>
<meta name="description" content="{esc_attr(series["desc"])}">
<meta property="og:title" content="{esc_attr(series["name"])}">
<meta property="og:description" content="{esc_attr(series["desc"])}">
<meta property="og:image" content="{SITE}/kim-avatar.png">
<meta property="og:url" content="{url}">
<meta property="og:type" content="website">
<meta property="og:locale" content="th_TH">
<link rel="canonical" href="{url}">
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="alternate" type="application/rss+xml" title="Kim Wannachar" href="/feed.xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Trirong:ital,wght@0,300;0,400;0,500;1,300&family=Anuphan:wght@300;400;500;600&display=swap" rel="stylesheet">
<style>{ARTICLE_CSS}
  .s-list{{list-style:none;margin:8px 0 0;padding:0}}
  .s-list li{{padding:26px 0;border-bottom:1px solid var(--line)}}
  .s-list .ep{{display:block;font-size:.7rem;font-weight:600;letter-spacing:.18em;color:var(--navy-soft)}}
  .s-list a{{font-family:'Trirong',serif;font-size:1.25rem;color:var(--navy-deep);text-decoration:none}}
  .s-list a:hover{{text-decoration:underline;text-decoration-color:var(--pink-deep)}}
  .s-list p{{margin:6px 0 4px;color:var(--navy-soft);font-size:.95rem}}
  .s-desc{{color:var(--navy-soft);max-width:56ch}}
</style>
</head>
<body>

<nav>
  <div class="wrap nav-inner">
    <a class="logo" href="/">Kim <span>Wannachar</span></a>
    <a class="back" href="/#series">← ซีรีส์ทั้งหมด</a>
  </div>
</nav>

<main>
  <div class="wrap">
    <div class="a-head">
      <span class="a-tag">ซีรีส์ · {len(parts)} ตอน</span>
      <h1>{esc(series["name"])}</h1>
      <p class="s-desc">{esc(series["desc"])}</p>
    </div>
    <ol class="s-list">
{rows}
    </ol>
  </div>
</main>

{SITE_FOOTER}
{ANALYTICS}
</body>
</html>
'''


def write_series_pages(all_metas):
    for series in load_series():
        out = SERIES_DIR / series["slug"] / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_series_page(series, all_metas), encoding="utf-8")


def load_all_metas():
    metas = [json.loads(f.read_text(encoding="utf-8"))
             for f in ARTICLES_DIR.glob("*/meta.json")]
    metas.sort(key=lambda m: m["pub_iso"], reverse=True)
    return metas


def process_item(item, overrides):
    override = overrides.get(medium_slug(item["link"]))
    slug = derive_slug(item["link"], override)
    swatch, tag_default = classify(item["categories"], item["title"])
    if override:
        desc = override.get("desc_th") or excerpt_from_content(item["content"])
        tag = override.get("tag_th", tag_default)
        swatch = override.get("swatch", swatch)
    else:
        desc = excerpt_from_content(item["content"])
        tag = tag_default

    article_dir = ARTICLES_DIR / slug
    article_dir.mkdir(parents=True, exist_ok=True)
    content_html = download_images(item["content"], article_dir)

    first_img = re.search(r'<img[^>]+src="(img-[^"]+)"', content_html)
    dt = parsedate_to_datetime(item["pub_raw"])
    meta = {
        "slug": slug,
        "title": item["title"],
        "desc": desc,
        "tag": tag,
        "swatch": swatch,
        "popular": bool(override and override.get("popular")),
        "date_th": thai_date(item["pub_raw"]),
        "pub_raw": item["pub_raw"],
        "pub_iso": dt.isoformat(),
        "medium_url": item["link"],
        "site_first": bool(override and override.get("site_first")),
        "image": first_img.group(1) if first_img else None,
    }
    (article_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (article_dir / "index.html").write_text(
        render_article_page(meta, item["content"] and content_html), encoding="utf-8")
    return meta


def is_response(item, overrides) -> bool:
    """Medium's RSS feed mixes the author's *responses* (comments left on
    other people's posts) in with real articles.  Real posts carry the
    author's tags as <category> elements; responses never have any — so
    an item without categories is treated as a response and skipped.

    Caveat: an article published on Medium with no tags at all would be
    skipped too.  To rescue one, tag it on Medium, or add
    "force_include": true under its Medium slug in
    data/medium-overrides.json."""
    if item["categories"]:
        return False
    override = overrides.get(medium_slug(item["link"]))
    return not (override and override.get("force_include"))


def main():
    if "--refresh-only" in sys.argv:
        # Rebuild pages/indexes/feed from what is already on disk; no network.
        all_metas = load_all_metas()
        refresh_article_pages(all_metas)
        write_indexes(all_metas)
        write_series_pages(all_metas)
        build_feed()
        print(f"Refreshed {len(all_metas)} article pages from disk.")
        return

    xml_text = fetch(FEED_URL).decode("utf-8")
    items = parse_items(xml_text)
    if not items:
        print("No items found in feed; nothing changed.", file=sys.stderr)
        sys.exit(1)

    overrides = {}
    if OVERRIDES_PATH.exists():
        overrides = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))

    posts = []
    for item in items:
        if is_response(item, overrides):
            print(f"  skip response (no tags): {item['title'][:60]}",
                  file=sys.stderr)
            continue
        posts.append(item)
    if not posts:
        print("Feed contained only responses; nothing changed.", file=sys.stderr)
        sys.exit(1)

    fresh = [process_item(item, overrides) for item in posts]

    # Collect EVERY article — feed items plus any manually imported ones —
    # sorted newest first, then rebuild both index views from them.
    all_metas = load_all_metas()

    refresh_article_pages(all_metas)
    write_indexes(all_metas)
    write_series_pages(all_metas)
    total = build_feed()
    print(f"Refreshed {len(fresh)} pages from the feed; homepage teases the "
          f"latest {min(HOME_LATEST, total)}, /articles/ and feed.xml list {total}.")


if __name__ == "__main__":
    main()
