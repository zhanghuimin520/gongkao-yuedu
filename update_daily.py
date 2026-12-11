# -*- coding: utf-8 -*-
"""公考言语每日精读 - 每日文章抓取 + 词例索引(usage.json)
零第三方依赖(仅标准库), GitHub Actions(ubuntu) 与本机均可运行。
职责:
  1. 每日精选文章: manual.txt > 新华网评/光明网按主题筛选 > 人民网RSS简读兜底 → article.json / history.json
  2. 词例索引: 将当日列表页出现的全部文章(上限40篇)按词抽取例句 → usage.json(每词保留最近5句, 近1年)
     去重依据 crawled.json(URL清单, 只保留近15天, 防止同文重复抓取)
说明: 人民网文章页有 Flash 反爬取不到全文; 求是网列表页失效, 均无法收录全文。
"""
import json
import gzip
import zlib
import os
import re
import sys
import datetime
import urllib.request
import urllib.parse
from html import unescape

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# 五大主题与筛选关键词(对应逻辑填空素材要求)
THEMES = {
    "乡村振兴": ["乡村", "振兴", "三农", "农业", "农民", "粮食", "种子", "耕地", "县域", "农村"],
    "科技自立自强": ["科技", "创新", "芯片", "人工智能", "智能", "自主", "攻关", "人才", "研发", "数字化"],
    "文化传承": ["文化", "传统", "文物", "非遗", "遗产", "古籍", "文明", "戏曲", "文脉", "博物馆"],
    "生态保护": ["生态", "绿色", "环境", "长江", "黄河", "低碳", "污染", "湿地", "青山", "生物多样"],
    "基层治理": ["基层", "治理", "社区", "民生", "服务", "群众", "干部", "作风", "网格", "枫桥"],
}

# 全文来源(经实测全链路可用)
SOURCES = [
    {
        "name": "新华网评",
        "lists": [
            "http://www.xinhuanet.com/comments/",
            "http://www.xinhuanet.com/comments/wpgd/index.html",
            "http://www.xinhuanet.com/comments/wpyc/index.html",
            "https://www.xinhuanet.com/comments/",
        ],
        "href_pat": r"xinhuanet\.com/comments/\d{8}/[0-9a-f]{8,}/c\.html",
        "content_pats": [
            r'<div[^>]+id="detail"[^>]*>(.*?)</div>',
            r'<div[^>]+class="[^"]*(?:article|content|text)[^"]*"[^>]*>(.*?)</div>',
        ],
    },
    {
        "name": "光明网",
        "lists": ["https://www.gmw.cn/"],
        "href_pat": r"content_\d+\.htm",
        "content_pats": [
            r'<div[^>]+class="[^"]*u-mainText[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]+class="[^"]*(?:article|content|text)[^"]*"[^>]*>(.*?)</div>',
        ],
    },
]

RSS_FALLBACK = {
    "name": "人民网观点·简读",
    "url": "http://www.people.com.cn/rss/opinion.xml",
}

# 人民网 RSS 频道(实测可用, 每频道50-100条含摘要; mil 已失效)
RSS_FEEDS = ["opinion", "politics", "finance", "society", "culture",
             "scitech", "world", "edu", "health", "sports"]

JUNK = ["责任编辑", "责编", "版式设计", "排版", "推荐阅读", "相关阅读", "更多精彩", "扫一扫"]

VOCAB_WORDS = set()
_vp = os.path.join(HERE, "vocab.json")
if os.path.exists(_vp):
    try:
        VOCAB_WORDS = set(w["w"] for w in json.load(open(_vp, encoding="utf-8"))["words"])
    except Exception:
        pass


def vocab_hits(text):
    """正文中的高频词命中数(用于选题时的词汇密度偏好)"""
    if not VOCAB_WORDS:
        return 0
    return sum(1 for w in VOCAB_WORDS if w in text)


def bjt_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def fetch(url, timeout=45, retry=2):
    last = None
    for i in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Accept-Encoding": "gzip, deflate",
                "Referer": "https://www.baidu.com/",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            elif raw[:2] in (b"\x78\x9c", b"\x78\x01"):
                raw = zlib.decompress(raw)
            for enc in ("utf-8", "gb18030"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "ignore")
        except Exception as e:
            last = e
    raise last


def url_date(url):
    """从URL提取日期字符串 YYYY-MM-DD(取不到返回空串)"""
    m = re.search(r"/(\d{4})-?(\d{2})/(\d{2})/", url)
    if m:
        return "%s-%s-%s" % m.groups()
    m = re.search(r"/comments/(\d{4})(\d{2})(\d{2})/", url)
    if m:
        return "%s-%s-%s" % m.groups()
    return ""


def url_days_ago(url):
    d = url_date(url)
    if d:
        try:
            dt = datetime.date(*map(int, d.split("-")))
            return (datetime.date.today() - dt).days
        except Exception:
            pass
    return 99


def seen_urls():
    """当前文章与历史文章URL集合, 用于选题去重"""
    urls = set()
    for fn in ("article.json", "history.json"):
        p = os.path.join(HERE, fn)
        if os.path.exists(p):
            try:
                data = json.load(open(p, encoding="utf-8"))
                if fn == "article.json" and data.get("original_url"):
                    urls.add(data["original_url"])
                else:
                    for it in data.get("items", []):
                        urls.add(it.get("url", ""))
            except Exception:
                pass
    return urls


def collect_candidates(src, theme_keys, urls, limit=8):
    """抓列表页, 返回候选 [{title,url,score,days}] 按 (主题分降序, 日期近) 排序"""
    out, seen = [], set()
    for list_url in src["lists"]:
        try:
            html = fetch(list_url)
        except Exception:
            continue
        for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>([^<]{6,80})</a>', html):
            href, title = m.group(1), m.group(2).strip()
            if not title or title in seen:
                continue
            seen.add(title)
            abs_url = urllib.parse.urljoin(list_url, href)
            if not re.search(src["href_pat"], abs_url) or abs_url in urls:
                continue
            score = sum(1 for k in theme_keys if k in title)
            out.append({"title": title, "url": abs_url,
                        "score": score, "days": url_days_ago(abs_url)})
        if len(out) >= limit * 3:
            break
    if not out:
        print("[nolist]", src["name"], "所有列表页均抓取失败")
    out.sort(key=lambda x: (-x["score"], x["days"]))
    return out[:limit * 2]


def rss_candidates(theme_keys, urls):
    """人民网RSS摘要候选(简读兜底)"""
    xml = fetch(RSS_FALLBACK["url"])
    items = re.findall(r"<item>(.*?)</item>", xml, re.S)
    out = []
    for it in items[:40]:
        tm = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S)
        lm = re.search(r"<link>(.*?)</link>", it, re.S)
        if not tm or not lm:
            continue
        title = tm.group(1).strip()
        link = lm.group(1).strip()
        if link in urls:
            continue
        desc = ""
        dm = re.search(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", it, re.S)
        if dm:
            desc = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", dm.group(1)))).strip()
        score = sum(1 for k in theme_keys if k in title)
        score += 1 if any(k in desc for k in theme_keys) else 0
        out.append({"title": title, "url": link, "score": score, "desc": desc})
    out.sort(key=lambda x: -x["score"])
    return out[:5]


def extract_article(html, src):
    body = None
    for pat in src["content_pats"]:
        m = re.search(pat, html, re.S)
        if m and len(m.group(1)) > 400:
            body = m.group(1)
            break
    if not body:
        m = re.search(
            r'<div[^>]+(?:id|class)="[^"]*(?:content|article|text|TRS_Editor|highlight|detail)[^"]*"[^>]*>(.*?)</div>',
            html, re.S)
        body = m.group(1) if m else html
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", body, flags=re.S)
    paras = re.findall(r"<p[^>]*>(.*?)</p>", body, re.S)
    if len(paras) < 3:
        paras = re.findall(r"<(?:p|div)[^>]*>(.*?)</(?:p|div)>", body, re.S)
    clean = []
    for p in paras:
        t = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", p))).strip()
        if len(t) < 15 or any(j in t for j in JUNK):
            continue
        if t not in clean:
            clean.append(t)
    if len(clean) < 3:
        t = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", body))).strip()
        clean = [x.strip() for x in re.split(r"[。\n]", t) if len(x.strip()) >= 15][:80]
    return clean[:60]


def extract_title(html, fallback):
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', html)
    if not m:
        m = re.search(r"<title[^>]*>([^<]+)</title>", html)
    t = m.group(1) if m else fallback
    t = re.sub(r"[-_—|｜].*$", "", t).strip()
    return t[:80] or fallback


def extract_pubtime(html, url):
    # 1) URL日期最可靠(光明网 /2026-12/09/, 新华网 /comments/20261208/)
    d = url_date(url)
    if d:
        y, m, dd = d.split("-")
        return "%s年%s月%s日" % (y, int(m), int(dd))
    # 2) meta publishdate / enpproperty date
    m = re.search(r'name="publishdate"[^>]*content="(\d{4})-(\d{2})-(\d{2})', html)
    if not m:
        m = re.search(r"<date>(\d{4})-(\d{2})-(\d{2})", html)
    if m:
        return "%s年%s月%s日" % (m.group(1), int(m.group(2)), int(m.group(3)))
    # 3) 兜底: 页面首个年月日(可能取到推荐阅读日期, 仅前两种都取不到时用)
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", html)
    if m:
        return "%s年%s月%s日" % m.groups()
    return ""


def detect_theme(text):
    best, best_score = list(THEMES)[0], 0
    for theme, keys in THEMES.items():
        s = sum(1 for k in keys if k in text)
        if s > best_score:
            best, best_score = theme, s
    return best


def write_fail_status():
    old = os.path.join(HERE, "article.json")
    if os.path.exists(old):
        try:
            data = json.load(open(old, encoding="utf-8"))
            data["status"] = "fail"
            data["updated"] = bjt_now().strftime("%Y-%m-%d %H:%M")
            json.dump(data, open(old, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass


def save_article(data):
    with open(os.path.join(HERE, "article.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    hist_path = os.path.join(HERE, "history.json")
    items = []
    if os.path.exists(hist_path):
        try:
            items = json.load(open(hist_path, encoding="utf-8")).get("items", [])
        except Exception:
            items = []
    if not items or items[0].get("url") != data["original_url"]:
        items.insert(0, {"date": data["date"], "theme": data["theme"],
                         "title": data["title"], "source": data["source"],
                         "url": data["original_url"]})
        items = items[:366]  # 近1年(366天)
        with open(hist_path, "w", encoding="utf-8") as f:
            json.dump({"items": items}, f, ensure_ascii=False, indent=1)


# ---------------- 词例索引 usage.json ----------------

def load_usage():
    p = os.path.join(HERE, "usage.json")
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8")).get("words", {})
        except Exception:
            pass
    return {}


def save_usage(words):
    cut = (datetime.date.today() - datetime.timedelta(days=366)).isoformat()
    out = {}
    for w, lst in words.items():
        lst = [e for e in lst if e.get("d", "") >= cut]
        lst.sort(key=lambda x: x.get("d", ""), reverse=True)
        if lst:
            out[w] = lst[:5]
    with open(os.path.join(HERE, "usage.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": bjt_now().strftime("%Y-%m-%d %H:%M"), "words": out},
                  f, ensure_ascii=False, indent=1)


def load_crawled():
    p = os.path.join(HERE, "crawled.json")
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8")).get("urls", [])
        except Exception:
            pass
    return []


def save_crawled(urls):
    keep = [u for u in urls if url_days_ago(u) <= 15]
    with open(os.path.join(HERE, "crawled.json"), "w", encoding="utf-8") as f:
        json.dump({"urls": keep}, f)


def index_article(paras, title, url, date_str, words):
    """从一篇文章中按词抽取例句(每词每文章最多1句)"""
    if not VOCAB_WORDS:
        return
    text = "".join(paras)
    for w in VOCAB_WORDS:
        if w not in text:
            continue
        for p in paras:
            if w not in p:
                continue
            for s in re.split(r"(?<=[。！？；])", p):
                if w in s:
                    sen = s.strip()
                    if len(sen) > 150:
                        sen = sen[:150] + "…"
                    lst = words.setdefault(w, [])
                    if not any(e["u"] == url and e["s"] == sen for e in lst):
                        lst.append({"d": date_str, "t": title[:60], "u": url, "s": sen})
                    break
            break


def rss_densify(words, crawled, today):
    """人民网 RSS 摘要片段入词例索引(文章页有反爬拿不到全文, 摘要段落作片段用例)"""
    n = 0
    for name in RSS_FEEDS:
        try:
            xml = fetch("http://www.people.com.cn/rss/%s.xml" % name,
                        timeout=25, retry=1)
        except Exception as e:
            print("[rss skip]", name, type(e).__name__)
            continue
        for it in re.findall(r"<item>(.*?)</item>", xml, re.S):
            tm = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S)
            lm = re.search(r"<link>(.*?)</link>", it, re.S)
            if not tm or not lm:
                continue
            title = tm.group(1).strip()
            link = lm.group(1).strip()
            if link in crawled:
                continue
            desc = ""
            dm = re.search(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", it, re.S)
            if dm:
                desc = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", dm.group(1)))).strip()
            paras = [x.strip() for x in re.split(r"[。\n]", desc) if len(x.strip()) >= 15]
            if not paras:
                paras = [desc] if desc else []
            index_article(paras, title, link, url_date(link) or today, words)
            crawled.add(link)
            n += 1
    print("[rss densify] 人民网摘要收录:", n)
    return n


def densify_usage(extra=None):
    """收录当日列表页全部文章的词例(上限40篇) + 精选文章(extra) + 人民网RSS摘要"""
    words = load_usage()
    crawled = set(load_crawled())
    today = bjt_now().date().isoformat()
    if extra:
        title, url, paras = extra
        index_article(paras, title, url, today, words)
    cand = []
    for src in SOURCES:
        try:
            cand += collect_candidates(src, [], set(), limit=40)
        except Exception as e:
            print("[densify skip]", src["name"], type(e).__name__)
    n = 0
    seen = set()
    for c in cand:
        if c["url"] in crawled or c["url"] in seen:
            continue
        seen.add(c["url"])
        if n >= 40:
            break
        try:
            html = fetch(c["url"], timeout=25, retry=1)
            paras = extract_article(html, SOURCES[1] if "gmw" in c["url"] else SOURCES[0])
            if len(paras) < 3:
                continue
            index_article(paras, extract_title(html, c["title"]), c["url"], today, words)
            crawled.append(c["url"])
            n += 1
        except Exception:
            continue
    try:
        rss_densify(words, crawled, today)
    except Exception as e:
        print("[rss densify fail]", type(e).__name__)
    save_usage(words)
    save_crawled(list(crawled))
    print("[densify] 本次收录文章:", n)
    return n


def main():
    bjt = bjt_now()
    today = bjt.date().isoformat()
    now = bjt.strftime("%Y-%m-%d %H:%M")
    theme = list(THEMES)[bjt.timetuple().tm_yday % 5]
    theme_keys = THEMES[theme]
    urls = seen_urls()
    chosen_score = 0

    # 1) 手动指定优先
    manual_path = os.path.join(HERE, "manual.txt")
    manual = None
    if os.path.exists(manual_path):
        for line in open(manual_path, encoding="utf-8"):
            line = line.strip()
            if line.startswith("http"):
                for src in SOURCES:
                    if re.search(src["href_pat"], line):
                        manual = (src, "手动指定", line)
                        break
                if manual:
                    break

    # 2) 全文来源按主题筛选(逐个候选尝试, 优先主题分高+高频词命中多+日期新的)
    if not manual:
        cands_all = []
        for src in SOURCES:
            try:
                cands_all += [(c, src) for c in collect_candidates(src, theme_keys, urls)]
            except Exception as e:
                print("[skip]", src["name"], type(e).__name__)
        cands_all.sort(key=lambda x: (-x[0]["score"], x[0]["days"]))
        best_full = None
        for c, src in cands_all[:8]:
            try:
                html = fetch(c["url"])
                paras = extract_article(html, src)
                if len(paras) < 3:
                    continue
                hits = vocab_hits(c["title"] + "".join(paras[:20]))
                key = (c["score"], hits, -c["days"])
                if best_full is None or key > best_full[0]:
                    best_full = (key, src, c["title"], c["url"], html, paras)
                    chosen_score = c["score"]
                if c["score"] >= 1 and hits >= 3:
                    break
            except Exception as e:
                print("[tryfail]", src["name"], type(e).__name__, c["url"])
                continue
        if best_full:
            manual = best_full[1:]

    # 3) 人民网RSS 简读兜底
    brief = False
    if not manual:
        try:
            rc = rss_candidates(theme_keys, urls)
            if rc:
                best = rc[0]
                paras = [best["desc"]] if best["desc"] else []
                if paras:
                    brief = True
                    title = best["title"]
                    url = best["url"]
                    data = {
                        "date": today, "theme": detect_theme(title + paras[0]),
                        "title": title, "source": RSS_FALLBACK["name"],
                        "original_url": url, "publish_time": "",
                        "paragraphs": paras, "status": "ok", "brief": True,
                        "updated": now,
                    }
                    save_article(data)
                    print("OK(brief):", data["theme"], "|", title, "|", url)
                    try:
                        densify_usage(extra=(title, url, paras))
                    except Exception as e:
                        print("[densify fail]", type(e).__name__)
                    return
        except Exception as e:
            print("[rssfail]", type(e).__name__)

    if not manual:
        print("NO_ARTICLE: all sources failed")
        write_fail_status()
        try:
            densify_usage()
        except Exception:
            pass
        return

    if len(manual) == 3:  # 手动指定但正文未取
        src, title0, url = manual
        try:
            html = fetch(url)
            paras = extract_article(html, src)
            if len(paras) < 3:
                raise ValueError("content too short")
            manual = (src, title0, url, html, paras)
        except Exception as e:
            print("FETCH_FAIL:", type(e).__name__, url)
            write_fail_status()
            return

    src, title0, url, html, paras = manual
    title = extract_title(html, title0)
    real_theme = theme
    if title0 == "手动指定" or chosen_score == 0:
        real_theme = detect_theme(title + "".join(paras[:5]))

    data = {
        "date": today, "theme": real_theme, "title": title,
        "source": src["name"], "original_url": url,
        "publish_time": extract_pubtime(html, url),
        "paragraphs": paras, "status": "ok", "updated": now,
    }
    save_article(data)
    print("OK:", real_theme, "|", title, "|", url)

    # 4) 词例索引: 精选文章 + 当日列表页全部文章
    try:
        densify_usage(extra=(title, url, paras))
    except Exception as e:
        print("[densify fail]", type(e).__name__)


if __name__ == "__main__":
    main()
