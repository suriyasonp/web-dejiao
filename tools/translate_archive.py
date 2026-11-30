"""Build static Thai reading pages from the categories represented on this site."""
from collections import deque
from functools import lru_cache
from html import escape
from pathlib import Path
import os
import sys
import re
import subprocess
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import ctranslate2
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from transformers import M2M100Tokenizer
from urllib3.util.retry import Retry

SITE = "https://www.dedjaonism.org"
CATEGORIES = ("about voices masters history canon virtues precepts practice rites "
              "festivals luan organization education").split()
MODEL = "facebook/m2m100_418M"
session = requests.Session()
session.headers.update({"User-Agent": "Dejiao-Thai-Archive/1.0"})
session.mount("https://", HTTPAdapter(max_retries=Retry(
    total=4, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504))))
thai = {}
pages = {}
sections = {}


def canonical(url):
    parts = urlsplit(url)
    if parts.hostname not in {"www.dedjaonism.org", "dedjaonism.org"}:
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query)
             if k in {"start", "limitstart", "id", "catid", "option", "view", "Itemid"}]
    return urlunsplit(("https", "www.dedjaonism.org", parts.path, urlencode(sorted(query)), ""))


@lru_cache(maxsize=48)
def fetch(url):
    response = session.get(url, timeout=(15, 60))
    response.raise_for_status()
    return BeautifulSoup(response.content, "html.parser", from_encoding="utf-8")


def links(node, selector, base):
    for a in node.select(selector):
        href = a.get("href")
        if href and not href.startswith(("#", "javascript:")):
            link = canonical(urljoin(base, href))
            if link:
                yield link


def inventory(root):
    queue, seen, articles = deque([root]), set(), {}
    while queue:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        dom = fetch(url)
        listing = dom.select_one(".category-list, .content-category, .com-content-category, .blog")
        if listing is None:
            alternate = url.replace("://www.dedjaonism.org", "://dedjaonism.org")
            listing = fetch(alternate).select_one(".category-list, .content-category, .com-content-category, .blog")
        if listing is None:
            raise ValueError(f"Unrecognized category layout: {url}")
        for selector in ("td.list-title a", "td a[href]", ".items-row h2 a", ".items-leading h2 a"):
            for link in links(listing, selector, url):
                match = re.search(r"/(\d+)-[^/]+/?$", urlsplit(link).path)
                if match:
                    articles[int(match[1])] = link
        for link in links(listing, ".pagination a, .cat-children h3 a, .cat-children h4 a, "
                          ".cat-children .item-title a, .com-content-category__children a", url):
            if link not in seen:
                queue.append(link)
        if not articles and len(seen) == 1 and not queue:
            msg = listing.get_text(strip=True)
            if not any(word in msg for word in ("沒有文章", "没有文章", "no articles", "There are no articles")):
                raise ValueError(f"Could not account for contents of {url}")
    return articles


def read_article(url):
    dom = fetch(url)
    item = dom.select_one(".item-page, article.com-content-article")
    if not item:
        raise ValueError(f"Missing article: {url}")
    title = item.select_one("[itemprop=headline], .page-header h2, h1, h2")
    body = item.select_one('[itemprop="articleBody"], .com-content-article__body')
    if title is None or body is None:
        raise ValueError(f"Missing title or body: {url}")
    title = title.get_text(" ", strip=True)
    attachments = [(tag.get("src") or tag.get("data") or tag.get("href")) for tag in body.select("object, iframe, embed, a[href]")]
    for bad in body.select("script,style,iframe,form,.pagenav,.actions"):
        bad.decompose()
    # Keep visible source order across inline styles and nested containers.
    for br in body.find_all("br"):
        br.replace_with("\n")
    for block in body.select("p,div,h2,h3,h4,li,tr,blockquote,figcaption"):
        block.insert_before("\n")
        block.append("\n")
    lines = [re.sub(r"\s+", " ", line).strip() for line in body.get_text().splitlines()]
    lines = [s for s in lines if s and s != title]
    imgs = []
    for img in body.select("img[src]"):
        src = urljoin(url, img["src"])
        if urlsplit(src).scheme in ("https", "http"):
            imgs.append(src)
    if not lines:
        for src in imgs:
            host = urlsplit(src).hostname or ""
            if host not in ("dedjaonism.org", "www.dedjaonism.org") and not host.endswith(".googleusercontent.com"):
                continue
            try:
                response = session.get(src, timeout=20, allow_redirects=False)
                if response.status_code != 200 or not response.headers.get("Content-Type", "").startswith("image/"):
                    continue
                result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "chi_tra+chi_sim"],
                                        input=response.content, capture_output=True, timeout=90)
                recognized = result.stdout.decode().strip()
                if result.returncode == 0 and re.search("[一-鿿]", recognized):
                    lines.extend(filter(None, recognized.splitlines()))
            except (requests.RequestException, subprocess.TimeoutExpired):
                continue
        if not lines:
            print("No transcribable source body:", url, "media:", imgs, attachments, flush=True)
    author = item.select_one('[itemprop="author"], .createdby')
    return title, lines, imgs, author.get_text(" ", strip=True) if author else ""


def translate_all(strings):
    model_dir = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "dejiao-m2m-int8"
    if not model_dir.exists():
        subprocess.run(["ct2-transformers-converter", "--model", MODEL, "--output_dir",
                        str(model_dir), "--quantization", "int8"], check=True)
    tokenizer = M2M100Tokenizer.from_pretrained(MODEL, src_lang="zh", tgt_lang="th")
    engine = ctranslate2.Translator(str(model_dir), device="cpu", compute_type="int8",
                                    intra_threads=min(8, os.cpu_count() or 2))
    chunks, groups = {}, {}
    for s in strings:
        if not re.search(r"[一-鿿A-Za-z]", s):
            thai[s] = s
            continue
        # Prefer punctuation boundaries for long source paragraphs.
        parts, buf = [], []
        for phrase in re.findall(r"[^。！？；，,!?;]+[。！？；，,!?;]*|[。！？；，,!?;]+", s):
            phrase_ids = tokenizer.encode(phrase, add_special_tokens=False)
            if buf and len(buf) + len(phrase_ids) > 135:
                parts.append(tuple(buf))
                buf = []
            buf.extend(phrase_ids)
            while len(buf) > 155:
                parts.append(tuple(buf[:155]))
                buf = buf[155:]
        if buf:
            parts.append(tuple(buf))
        if not parts:
            parts = [tuple(tokenizer.encode(s, add_special_tokens=False))]
        groups[s] = parts
        chunks.update(dict.fromkeys(parts))
    ordered = sorted(chunks, key=len)
    def decode_batch(batch):
        source = [tokenizer.convert_ids_to_tokens(
            tokenizer.build_inputs_with_special_tokens(list(ids))) for ids in batch]
        prefix = tokenizer.get_lang_token("th")
        result = engine.translate_batch(source, target_prefix=[[prefix] for _ in batch],
                                        beam_size=2, max_decoding_length=480,
                                        no_repeat_ngram_size=5)
        values = []
        for ids, pred in zip(batch, result):
            tokens = pred.hypotheses[0]
            value = tokenizer.decode(tokenizer.convert_tokens_to_ids(tokens),
                                     skip_special_tokens=True).strip()
            if not value or len(tokens) >= 480:
                if len(ids) > 4:
                    mid = len(ids) // 2
                    value = " ".join(decode_batch([ids[:mid], ids[mid:]]))
                else:
                    value = tokenizer.decode(list(ids), skip_special_tokens=True).strip()
            values.append(value)
        return values

    for offset in range(0, len(ordered), 16):
        batch = ordered[offset:offset + 16]
        chunks.update(zip(batch, decode_batch(batch)))
        if offset % 512 == 0:
            print("Translated chunks", offset, "/", len(ordered), flush=True)
    for s, parts in groups.items():
        thai[s] = " ".join(chunks[part] for part in parts)


def main():
    selected = sys.argv[1:] or CATEGORIES
    for name in selected:
        if name not in CATEGORIES:
            raise ValueError(name)
        template = BeautifulSoup(Path(name + ".html").read_text(), "html.parser")
        root = canonical(template.select_one("a.source")["href"])
        articles = inventory(root)
        print(name, len(articles), flush=True)
        sections[name] = articles
        for aid, url in articles.items():
            if aid not in pages and aid != 51:
                pages[aid] = (url, *read_article(url))
    if not pages:
        print("No articles listed", selected, flush=True)
        return
    translate_all(dict.fromkeys(s for _, title, lines, _, _ in pages.values() for s in [title, *lines]))
    for name, articles in sections.items():
        category_file = Path(name + ".html")
        template = category_file.read_text()
        entries = []
        for aid in articles:
            if aid == 51:
                entries.append('<li><a href="organization.html#incense-tripod">การวางกระถางธูปสามขา</a></li>')
                continue
            url, title, lines, imgs, author = pages[aid]
            if not lines:
                continue
            filename = f"article-{aid}.html"
            heading = escape(thai[title])
            entries.append(f'<li><a href="{filename}">{heading}</a></li>')
            out = BeautifulSoup(template, "html.parser")
            body = out.select_one("main article")
            body.clear()
            out.title.string = heading + " · เต็กก่า"
            article_html = (f'<p><a href="{name}.html">กลับไปสารบัญหมวด</a></p>'
                            f'<h1 id="article-title">{heading}</h1><p lang="zh">{escape(title)}</p>'
                            '<p>ฉบับแปลอัตโนมัติจากภาษาจีน</p>')
            article_html += "".join("<p>" + escape(s and thai[s]) + "</p>" for s in lines)
            article_html += "".join(f'<p><a href="{escape(src, quote=True)}">ภาพประกอบต้นฉบับ {i}</a></p>'
                                    for i, src in enumerate(imgs, 1))
            article_html += f'<p>{escape(author)} · <a href="{escape(url, quote=True)}">อ่านต้นฉบับภาษาจีน</a></p>'
            body.append(BeautifulSoup(article_html, "html.parser"))
            Path(filename).write_text(str(out), encoding="utf-8")
        dom = BeautifulSoup(template, "html.parser")
        old = dom.select_one("#archive-articles")
        if old:
            old.decompose()
        if entries:
            fragment = '<section id="archive-articles"><h2>บทความในหมวดนี้</h2><ul>' + "".join(entries) + "</ul></section>"
            dom.select_one("main article").append(BeautifulSoup(fragment, "html.parser"))
            category_file.write_text(str(dom), encoding="utf-8")
    for aid in pages:
        if not pages[aid][2]:
            continue
        assert Path(f"article-{aid}.html").is_file()
        if pages[aid][2] and not re.search("[ก-๙]", thai[pages[aid][1]]) and not re.search("[ก-๙]", " ".join(thai[s] for s in pages[aid][2])):
            print(f"Check original-language names or numerical text in article {aid}", flush=True)
    empty = [aid for aid, data in pages.items() if not data[2]]
    print(f"Archive pages: {len(pages)}; with body: {len(pages) - len(empty)}; unavailable bodies: {empty}", flush=True)


if __name__ == "__main__":
    main()
