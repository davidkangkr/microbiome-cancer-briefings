"""briefings/ 폴더를 읽어 index.html의 자동 부분(이번 주 카드·키워드 클라우드·브리핑 목록·개수)을 다시 만듭니다.

매주 화요일: 새 브리핑을 briefings/에 넣고 this_week.json의 date/label/items(파일명·짧은 제목·한 줄)를 이번 주 편으로 바꾼 뒤 python build_index.py 실행. 지도·시간축·계보·렌즈 등 나머지는 index.html 원본 그대로 유지됩니다.

이 저장소의 index.html은 흐름 지도(타임라인·주제 관계·연구 계보)가 중심입니다.
이 스크립트는 그 흐름 지도 부분을 건드리지 않고, 아래 두 주석 사이에 있는
브리핑 목록만 briefings/ 폴더의 메타데이터로 다시 채웁니다.

  <!-- BRIEFING_LIST_START --> ... <!-- BRIEFING_LIST_END -->

파일명 규칙: YYYY-MM-DD_author_topic.html
  예) 2021-03-26_sepich-poore_microbiome-human-cancer.html
새 저자가 생기면 아래 AUTHORS에 한 줄만 추가하세요 (없으면 파일명의 slug가 그대로 표시됩니다).
각 브리핑 HTML의 <head>에 아래 두 줄이 있으면 목록에 한 줄 요약과 키워드 태그가 표시됩니다:
  <meta name="description" content="한 줄 요약">
  <meta name="keywords" content="키워드1, 키워드2, 키워드3">

실행: python build_index.py
"""

import html
import json
import re
from collections import Counter
from pathlib import Path

AUTHORS = {
    "sepich-poore": "Gregory D. Sepich-Poore 외",
    "hekmatshoar": "Yalda Hekmatshoar 외",
    "narunsky-haziza": "Lian Narunsky-Haziza 외",
    "galloway-pena": "Jessica Galloway-Peña 외",
    "peng": "Ze-Chang Peng 외",
    "david": "David Kang (꿈많은사람2)",
    "wang": "Zhe Wang 외",
    "verma": "Vivek Verma 외",
    "zong": "Zhi Zong 외",
    "cao": "Yuanlong Cao 외",
    "hu": "Zixuan Hu 외",
    "meng-jiayi": "Jiayi Meng 외",
    "meng-yue": "Yue Meng 외",
    "fan": "Y Fan, X Wang",
    "lu": "Guan Lu 외",
    "lin": "Gao-Yang Lin 외",
    "paik": "백규현 (Kyu-Hyun Paik)",
    "du": "Du 외",
    "sokolovic": "Sokolović 외",
    "pekel": "Pekel 외",
    "zheng": "Zheng 외",
    "yu": "Chaoyang Yu 외",
    "oagdi": "Oagdi 외",
}

ROOT = Path(__file__).parent
FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_([a-z0-9-]+)_([a-z0-9-]+)\.html$")
START_MARKER = "<!-- BRIEFING_LIST_START -->"
END_MARKER = "<!-- BRIEFING_LIST_END -->"


def read_briefing_meta(path: Path) -> dict:
    """브리핑 HTML에서 제목·한 줄 요약·키워드를 읽는다."""
    text = path.read_text(encoding="utf-8")
    title_match = re.search(r"<title>(.*?)</title>", text, re.S)
    title = html.unescape(title_match.group(1).strip()) if title_match else path.stem
    # 목록에는 논문 제목만 보인다. 브라우저 탭용 사이트명 꼬리(" | 히포크라테스의 친구들")는 뗀다.
    suffix = " | 히포크라테스의 친구들"
    if title.endswith(suffix):
        title = title[: -len(suffix)].rstrip()
    meta = {"title": title}
    for key in ("description", "keywords"):
        found = re.search(rf'<meta name="{key}" content="([^"]*)"', text)
        meta[key] = html.unescape(found.group(1)).strip() if found else ""
    return meta


def collect_briefings() -> tuple[list[dict], list[str]]:
    """briefings/ 폴더를 훑어 파일명 규칙에 맞는 브리핑 목록을 만든다."""
    found, skipped = [], []
    for path in sorted((ROOT / "briefings").glob("*.html")):
        m = FILENAME_RE.match(path.name)
        if not m:
            skipped.append(path.name)
            continue
        date, author, _topic = m.groups()
        found.append(
            {
                "date": date,
                "author": author,
                "href": f"briefings/{path.name}",
                **read_briefing_meta(path),
            }
        )
    found.sort(key=lambda item: item["date"], reverse=True)
    return found, skipped


def render_list_item(item: dict, this_week: set = frozenset()) -> str:
    """브리핑 한 건을 목록의 <li> 한 줄로 만든다."""
    author_name = AUTHORS.get(item["author"], item["author"])
    summary = (
        f'<p class="b-desc">{html.escape(item["description"])}</p>'
        if item["description"]
        else ""
    )
    tag_spans = "".join(
        f'<span class="b-tag">{html.escape(tag.strip())}</span>'
        for tag in item["keywords"].split(",")
        if tag.strip()
    )
    tags = f'<div class="b-tags">{tag_spans}</div>' if tag_spans else ""
    cls = ' class="this-week"' if item["href"].split("/")[-1] in this_week else ""
    return (
        f'<li{cls}><time>{item["date"]}</time> '
        f'<a href="{item["href"]}">{html.escape(item["title"])}</a> '
        f'<span class="b-who">{html.escape(author_name)}</span>'
        f"{summary}{tags}</li>"
    )


def render_list(items: list[dict], this_week: set = frozenset()) -> str:
    rows = "\n".join(render_list_item(item, this_week) for item in items)
    return f"<ul class=\"briefing-list\">\n{rows}\n</ul>"


def load_this_week() -> dict:
    f = ROOT / "this_week.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"date": "", "label": "", "items": []}

def render_this_week(tw: dict) -> str:
    cards = "".join(
        f'<div class="nb-card"><span class="new">NEW · 이번 주</span><h3>{html.escape(i["short"])}</h3>'
        f'<p>{html.escape(i["blurb"])}</p><a href="briefings/{i["file"]}">읽기</a></div>'
        for i in tw["items"])
    n = len(tw["items"])
    return (f'<h2>이번 주 새 브리핑 {n}편</h2><p class="tw-lead">{html.escape(tw["label"])}에 올라온 '
            f'{n}편입니다. 처음 오셨다면 여기서부터 읽으세요.</p>\n<div class="nb-cards">{cards}</div>')

def render_cloud(items: list[dict]) -> str:
    stop = {"마이크로바이옴", "microbiome", "cancer"}
    c = Counter(t.strip() for i in items for t in i["keywords"].split(",")
                if t.strip() and t.strip() not in stop and not re.search(r"\d{4}$", t.strip()))
    top = c.most_common(22)
    if not top: return ""
    mx = top[0][1]
    return "".join(f'<a class="s{1 + round(3 * n / mx)}" href="#papers" data-q="{html.escape(k)}">{html.escape(k)}</a>'
                   for k, n in top)

def replace_block(page: str, start: str, end: str, inner: str) -> str:
    if start not in page: return page
    a, b = page.index(start), page.index(end)
    return page[:a] + f"{start}\n{inner}\n{end}" + page[b + len(end):]

def main() -> None:
    items, skipped = collect_briefings()
    index_path = ROOT / "index.html"
    page = index_path.read_text(encoding="utf-8")
    start = page.index(START_MARKER)
    end = page.index(END_MARKER)
    tw = load_this_week()
    tw_files = {i["file"] for i in tw["items"]}
    page = page[:start] + f"{START_MARKER}\n{render_list(items, tw_files)}\n{END_MARKER}" + page[end + len(END_MARKER):]
    page = replace_block(page, "<!-- THIS_WEEK_START -->", "<!-- THIS_WEEK_END -->", render_this_week(tw))
    page = replace_block(page, "<!-- KEYWORD_CLOUD_START -->", "<!-- KEYWORD_CLOUD_END -->", render_cloud(items))
    crit = len(list((ROOT / "critical-readings").glob("*.html")))
    page = re.sub(r"(<!--BRIEFING_COUNT-->)\d+(<!--/BRIEFING_COUNT-->)", rf"\g<1>{len(items)}\g<2>", page)
    page = re.sub(r"(<!--CRITICAL_COUNT-->)\d+(<!--/CRITICAL_COUNT-->)", rf"\g<1>{crit}\g<2>", page)
    if tw.get("date"):
        page = re.sub(r"🆕 이번 주 · \d{4}-\d{2}-\d{2}", f"🆕 이번 주 · {tw['date']}", page)
    index_path.write_text(page, encoding="utf-8")
    print(f"index.html 브리핑 목록: {len(items)}개")
    for name in skipped:
        print(f"  ! 파일명 규칙에 맞지 않아 제외: {name}")


if __name__ == "__main__":
    main()
