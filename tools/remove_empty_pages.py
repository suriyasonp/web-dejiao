"""Remove source-verified empty pages and their navigation entries."""
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

# This category and article 495 had no source text, images or attachments.
EMPTY_CATEGORY = "assembly.html"
EMPTY_ARTICLE = "article-495.html"
NO_BODY = "หน้าต้นฉบับที่เข้าถึงได้ไม่มีเนื้อหาที่ถอดความได้"


def clean(root):
    removed = {EMPTY_CATEGORY, EMPTY_ARTICLE}
    for page in root.glob("article-*.html"):
        if NO_BODY in page.read_text():
            removed.add(page.name)
    for name in removed:
        (root / name).unlink(missing_ok=True)
    for page in root.glob("*.html"):
        html = page.read_text()
        if not any(name in html for name in removed):
            continue
        doc = BeautifulSoup(html, "html.parser")
        for link in list(doc.select("a[href]")):
            target = urlsplit(link["href"])
            if target.netloc or target.path.removeprefix("./") not in removed:
                continue
            container = link.find_parent("li")
            if container is None and link.find_parent("nav", class_="pagination"):
                container = link.find_parent("div")
            (container if container is not None else link).decompose()
        page.write_text(str(doc), encoding="utf-8")


if __name__ == "__main__":
    clean(Path("."))
