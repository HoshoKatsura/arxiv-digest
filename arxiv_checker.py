import datetime
import html
from itertools import groupby
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# 並べ替え順もこの辞書の定義順になります
CATEGORY_NAMES = {
    "cond-mat.dis-nn": "Disordered Systems and Neural Networks",
    "cond-mat.mtrl-sci": "Materials Science",
    "cond-mat.mes-hall": "Mesoscale and Nanoscale Physics",
    "cond-mat.other": "Other Condensed Matter",
    "cond-mat.quant-gas": "Quantum Gases",
    "cond-mat.stat-mech": "Statistical Mechanics",
    "cond-mat.str-el": "Strongly Correlated Electrons",
    "cond-mat.supr-con": "Superconductivity",
    "hep-th": "High Energy Physics - Theory",
    "math-ph": "Mathematical Physics",
    "nlin.CD": "Chaotic Dynamics",
    "nlin.SI": "Exactly Solvable and Integrable Systems",
}

CATEGORIES = list(CATEGORY_NAMES.keys())

CATEGORY_ALIASES = {
    "math.MP": "math-ph",
}

KEYWORDS = [
    "integrable",
    "integrability",
    "rigorous",
    "inequality",
    "inequalities",
    "inequaities",
    "frustration",
    "flat",
    "flat-",
    "SYK",
    "bound",
    "bounds",
    "bounded",
    "analytic",
    "analytical",
    "solvable",
    "soluble",
    "exact",
    "algebra",
    "algebras",
    "algebraic",
    "supersymmetric",
    "supersymmetry",
    "SUSY",
    "conformal",
    "CFT",
    "CFTs",
    "Bethe",
    "chain",
    "chains",
    "dissipation",
    "dissipative",
    "Lindblad",
    "scar",
    "scars",
    "scarred",
    "Witten",
    "Kitaev",
    "Sachdev",
    "Tachikawa",
    "Nakayama",
    "Yamazaki",
    "chaos",
    "chaotic",
    "Rydberg",
    "Majorana",
    "Fujii",
    "Morimae",
    "Tasaki",
    "Zamolodchikov",
    "Ising",
    "van der Waals",
    "magnon",
    "magnons",
    "magnet",
    "magnetic",
    "magnetism",
    "Tokura",
    "Nagaosa",
    "Kawasaki",
    "Hubbard",
    "topology",
    "topological",
    "learning",
    "quantum",
    "spin",
]


def normalize_cat(cat):
  return CATEGORY_ALIASES.get(cat, cat)


def build_regex(keywords):
  sorted_kw = sorted(set(keywords), key=len, reverse=True)
  patterns = []
  for kw in sorted_kw:
    escaped = re.escape(kw)
    if kw.endswith("-"):
      patterns.append(r"\b" + escaped)
    else:
      patterns.append(r"\b" + escaped + r"\b")
  return re.compile("(" + "|".join(patterns) + ")", re.IGNORECASE)


def _request_arxiv_page(cat_query, start, max_results, headers, retries=3):
  params = {
      "search_query": cat_query,
      "sortBy": "lastUpdatedDate",
      "sortOrder": "descending",
      "start": str(start),
      "max_results": str(max_results),
  }
  url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)

  for attempt in range(retries):
    req = urllib.request.Request(url, headers=headers)
    try:
      with urllib.request.urlopen(req, timeout=60) as res:
        return res.read()
    except urllib.error.HTTPError as e:
      print(
          f"arXiv API HTTP {e.code} (start={start}, attempt"
          f" {attempt + 1}/{retries})"
      )
      if attempt == retries - 1:
        raise
      time.sleep(10 * (attempt + 1))
    except (urllib.error.URLError, TimeoutError) as e:
      print(
          f"arXiv API network error: {e} (start={start}, attempt"
          f" {attempt + 1}/{retries})"
      )
      if attempt == retries - 1:
        raise
      time.sleep(10 * (attempt + 1))


def fetch_arxiv_papers(categories, total_results=750, page_size=250):
  cat_query = " OR ".join(f"cat:{c}" for c in categories)
  headers = {
      "User-Agent": "arxiv-daily-digest/1.0 (mailto:your-email@example.com)",
      "Accept": "application/atom+xml, application/xml;q=0.9, */*;q=0.8",
  }

  # 連続アクセスによる 403 回避のため、まずは 1 回のリクエストで全件取得を試みる
  try:
    single_page = _request_arxiv_page(
        cat_query, start=0, max_results=total_results, headers=headers
    )
    return [single_page]
  except urllib.error.HTTPError as e:
    # 403/429 は分割しても拒否されるためそのまま送出
    if e.code in (403, 429):
      raise
    print("Single-request fetch failed; falling back to paginated fetch...")
  except (urllib.error.URLError, TimeoutError):
    print("Single-request fetch timed out; falling back to paginated fetch...")

  # フォールバック：タイムアウト等の場合のみ 250 件ずつ（5 秒間隔）で取得
  xml_pages = []
  for start in range(0, total_results, page_size):
    page = _request_arxiv_page(
        cat_query, start=start, max_results=page_size, headers=headers
    )
    xml_pages.append(page)
    if start + page_size < total_results:
      time.sleep(5)

  return xml_pages


def parse_and_filter(xml_pages, regex):
  ns = {
      "atom": "http://www.w3.org/2005/Atom",
      "arxiv": "http://arxiv.org/schemas/atom",
  }

  now_utc = datetime.datetime.now(datetime.timezone.utc)
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_jst = now_utc.astimezone(jst).date()

  base_utc = datetime.datetime(
      today_jst.year,
      today_jst.month,
      today_jst.day,
      17,
      0,
      tzinfo=datetime.timezone.utc,
  )
  wd = today_jst.weekday()

  if wd in (0, 1):
    cutoff = base_utc - datetime.timedelta(days=4)
  elif wd in (2, 3, 4):
    cutoff = base_utc - datetime.timedelta(days=2)
  else:
    cutoff = base_utc - datetime.timedelta(days=wd - 2)

  lookback_hours = max(0, int((now_utc - cutoff).total_seconds() // 3600))

  matched_papers = []
  seen_ids = set()

  for xml_data in xml_pages:
    root = ET.fromstring(xml_data)
    for entry in root.findall("atom:entry", ns):
      id_el = entry.find("atom:id", ns)
      updated_el = entry.find("atom:updated", ns)
      published_el = entry.find("atom:published", ns)
      if id_el is None or updated_el is None or published_el is None:
        continue

      raw_id = id_el.text.strip()
      if "/abs/" not in raw_id:
        continue
      arxiv_id = raw_id.split("/abs/")[-1].split("v")[0]
      if arxiv_id in seen_ids:
        continue
      seen_ids.add(arxiv_id)

      updated_dt = datetime.datetime.fromisoformat(
          updated_el.text.strip().replace("Z", "+00:00")
      )
      published_dt = datetime.datetime.fromisoformat(
          published_el.text.strip().replace("Z", "+00:00")
      )

      if updated_dt < cutoff:
        continue

      title_el = entry.find("atom:title", ns)
      summary_el = entry.find("atom:summary", ns)
      title = " ".join((title_el.text or "").split())
      summary = " ".join((summary_el.text or "").split())
      combined_text = f"{title}\n{summary}"

      hits = regex.findall(combined_text)
      if not hits:
        continue

      unique_hits = sorted(
          set(h.lower() for h in hits),
          key=lambda x: combined_text.lower().find(x),
      )
      authors = [
          a.find("atom:name", ns).text.strip()
          for a in entry.findall("atom:author", ns)
          if a.find("atom:name", ns) is not None
      ]
      cats = [
          normalize_cat(c.attrib["term"])
          for c in entry.findall("atom:category", ns)
          if "term" in c.attrib
      ]

      primary_el = entry.find("arxiv:primary_category", ns)
      raw_main = (
          normalize_cat(primary_el.attrib["term"])
          if (primary_el is not None and "term" in primary_el.attrib)
          else (cats[0] if cats else "other")
      )

      if raw_main in CATEGORIES:
        display_cat = raw_main
      else:
        matched_in_list = [c for c in cats if c in CATEGORIES]
        display_cat = (
            min(matched_in_list, key=lambda c: CATEGORIES.index(c))
            if matched_in_list
            else raw_main
        )

      is_new = (updated_dt - published_dt).total_seconds() < 86400

      matched_papers.append({
          "id": arxiv_id,
          "url": f"https://arxiv.org/abs/{arxiv_id}",
          "pdf": f"https://arxiv.org/pdf/{arxiv_id}.pdf",
          "title": title,
          "summary": summary,
          "authors": ", ".join(authors),
          "main_category": display_cat,
          "categories": list(dict.fromkeys(cats)),
          "hits": unique_hits,
          "is_new": is_new,
          "updated_ts": updated_dt.timestamp(),
      })

  def sort_key(paper):
    cat = paper["main_category"]
    cat_rank = (
        (0, CATEGORIES.index(cat)) if cat in CATEGORIES else (1, 999)
    )
    return (cat_rank, -paper["updated_ts"])

  matched_papers.sort(key=sort_key)
  return matched_papers, lookback_hours


def highlight_text(text, regex):
  escaped = html.escape(text)
  return regex.sub(r"<mark>\1</mark>", escaped)


def generate_html(
    papers,
    regex,
    lookback_hours,
    output_path,
    default_mode="new",
    show_filter_bar=True,
):
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_str = datetime.datetime.now(jst).strftime("%Y-%m-%d %H:%M JST")

  new_count = sum(1 for p in papers if p["is_new"])
  upd_count = len(papers) - new_count

  nav_links = []
  sections_html = []

  for main_cat, group in groupby(papers, key=lambda p: p["main_category"]):
    group_papers = list(group)
    anchor_id = "cat-" + re.sub(r"[^a-zA-Z0-9_-]", "-", main_cat)
    cat_desc = CATEGORY_NAMES.get(main_cat, "")
    heading_label = (
        f"{html.escape(main_cat)} — {html.escape(cat_desc)}"
        if cat_desc
        else html.escape(main_cat)
    )

    nav_links.append(
        f'<a class="nav-pill" data-target="{anchor_id}"'
        f' href="#{anchor_id}">{html.escape(main_cat)} <span'
        f' class="pill-count">({len(group_papers)})</span></a>'
    )

    cards_html = []
    for p in group_papers:
      status = "new" if p["is_new"] else "updated"
      badge = (
          '<span class="badge new">NEW</span>'
          if p["is_new"]
          else '<span class="badge upd">Updated</span>'
      )
      cat_tags = " ".join(
          f'<span class="cat {"primary" if c == main_cat else ""}">{html.escape(c)}</span>'
          for c in p["categories"]
      )
      hit_tags = " ".join(
          f'<span class="kw">{html.escape(k)}</span>' for k in p["hits"]
      )
      title_hl = highlight_text(p["title"], regex)
      summary_hl = highlight_text(p["summary"], regex)

      cards_html.append(f"""
            <div class="card" data-status="{status}">
                <div class="meta">
                    {badge}
                    <a class="arxiv-id" href="{p['url']}" target="_blank">arXiv:{p['id']}</a>
                    <a class="pdf-link" href="{p['pdf']}" target="_blank">[PDF]</a>
                    {cat_tags}
                </div>
                <h3 class="title"><a href="{p['url']}" target="_blank">{title_hl}</a></h3>
                <div class="authors">{html.escape(p['authors'])}</div>
                <div class="hits">Matched: {hit_tags}</div>
                <p class="abstract">{summary_hl}</p>
            </div>
            """)

    sections_html.append(f"""
        <section id="{anchor_id}" class="cat-section">
            <h2 class="cat-heading">{heading_label} <span class="cat-count">({len(group_papers)})</span></h2>
            {''.join(cards_html)}
        </section>
        """)

  filter_bar_html = ""
  if show_filter_bar and papers:
    filter_bar_html = f"""
        <div class="filter-bar">
            <button class="filter-btn" data-filter="new" onclick="setFilter('new')">NEW のみ ({new_count})</button>
            <button class="filter-btn" data-filter="updated" onclick="setFilter('updated')">Updated のみ ({upd_count})</button>
            <button class="filter-btn" data-filter="all" onclick="setFilter('all')">すべて ({len(papers)})</button>
        </div>
        """

  nav_html = (
      f'<nav class="cat-nav">{"".join(nav_links)}</nav>' if nav_links else ""
  )
  body_content = (
      "\n".join(sections_html)
      if sections_html
      else "<p>該当する新着論文はありませんでした。</p>"
  )

  html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>arXiv Daily Digest ({today_str})</title>
<style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; max-width: 960px; margin: 24px auto; padding: 0 16px; background: #f8f9fa; color: #222; line-height: 1.55; }}
    header {{ border-bottom: 2px solid #b31b1b; padding-bottom: 12px; margin-bottom: 20px; }}
    h1 {{ font-size: 1.4rem; margin: 0 0 6px 0; color: #b31b1b; }}
    .sub {{ font-size: 0.9rem; color: #555; }}
    .filter-bar {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }}
    .filter-btn {{ background: #fff; border: 1px solid #b31b1b; color: #b31b1b; padding: 5px 12px; border-radius: 6px; font-size: 0.85rem; font-weight: 600; cursor: pointer; }}
    .filter-btn:hover {{ background: #fdf2f2; }}
    .filter-btn.active {{ background: #b31b1b; color: #fff; }}
    .cat-nav {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }}
    .nav-pill {{ background: #fff; border: 1px solid #d0d7de; color: #24292f; padding: 4px 10px; border-radius: 999px; font-size: 0.82rem; text-decoration: none; }}
    .nav-pill:hover {{ background: #b31b1b; color: #fff; border-color: #b31b1b; }}
    .cat-section {{ margin-top: 28px; }}
    .cat-heading {{ font-size: 1.15rem; color: #b31b1b; border-left: 4px solid #b31b1b; padding-left: 10px; margin-bottom: 14px; }}
    .cat-count {{ font-size: 0.9rem; color: #666; font-weight: normal; }}
    .card {{ background: #fff; border: 1px solid #e0e0e0; border-radius: 6px; padding: 16px 20px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(0,0,0,0.04); }}
    .meta {{ font-size: 0.85rem; margin-bottom: 6px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
    .badge {{ padding: 2px 6px; border-radius: 4px; font-weight: bold; font-size: 0.75rem; }}
    .badge.new {{ background: #d4edda; color: #155724; }}
    .badge.upd {{ background: #e2e3e5; color: #383d41; }}
    .arxiv-id {{ font-weight: bold; color: #b31b1b; text-decoration: none; }}
    .pdf-link {{ color: #0056b3; text-decoration: none; }}
    .cat {{ background: #f1f3f5; color: #495057; padding: 2px 6px; border-radius: 4px; font-size: 0.78rem; }}
    .cat.primary {{ background: #e7f1ff; color: #004085; font-weight: 600; }}
    .title {{ font-size: 1.1rem; margin: 6px 0; }}
    .title a {{ color: #111; text-decoration: none; }}
    .title a:hover {{ text-decoration: underline; }}
    .authors {{ font-size: 0.88rem; color: #444; margin-bottom: 8px; }}
    .hits {{ font-size: 0.82rem; margin-bottom: 10px; }}
    .kw {{ background: #fff3cd; border: 1px solid #ffeeba; color: #856404; padding: 1px 6px; border-radius: 4px; margin-right: 4px; display: inline-block; }}
    .abstract {{ font-size: 0.92rem; color: #333; margin: 0; }}
    mark {{ background-color: #fff176; padding: 0 2px; border-radius: 2px; }}
</style>
</head>
<body>
<header>
    <h1>arXiv Daily Filtered Digest</h1>
    <div class="sub">Generated: {today_str} | Total: <strong>{len(papers)}</strong> (NEW: <strong>{new_count}</strong>, Updated: <strong>{upd_count}</strong> | past {lookback_hours} hours)</div>
    {filter_bar_html}
    {nav_html}
</header>
<p id="empty-filter-msg" style="display:none;">選択中の条件に該当する論文はありません。</p>
{body_content}
<script>
function setFilter(mode) {{
    document.querySelectorAll('.filter-btn').forEach(function(btn) {{
        btn.classList.toggle('active', btn.dataset.filter === mode);
    }});

    var totalVisible = 0;
    document.querySelectorAll('.cat-section').forEach(function(sec) {{
        var cards = sec.querySelectorAll('.card');
        var visibleCount = 0;
        cards.forEach(function(card) {{
            var show = (mode === 'all') || (card.dataset.status === mode);
            card.style.display = show ? '' : 'none';
            if (show) visibleCount++;
        }});

        totalVisible += visibleCount;
        sec.style.display = visibleCount > 0 ? '' : 'none';
        var countEl = sec.querySelector('.cat-count');
        if (countEl) countEl.textContent = '(' + visibleCount + ')';

        var pill = document.querySelector('.nav-pill[data-target="' + sec.id + '"]');
        if (pill) {{
            pill.style.display = visibleCount > 0 ? '' : 'none';
            var pillCount = pill.querySelector('.pill-count');
            if (pillCount) pillCount.textContent = '(' + visibleCount + ')';
        }}
    }});

    var emptyMsg = document.getElementById('empty-filter-msg');
    if (emptyMsg) emptyMsg.style.display = (totalVisible === 0) ? '' : 'none';
}}

document.addEventListener('DOMContentLoaded', function() {{
    if (document.querySelector('.filter-bar')) {{
        setFilter('{default_mode}');
    }}
}});
</script>
</body>
</html>
"""
  os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
  with open(output_path, "w", encoding="utf-8") as f:
    f.write(html_doc)


if __name__ == "__main__":
  regex = build_regex(KEYWORDS)
  xml_pages = fetch_arxiv_papers(CATEGORIES)
  papers, hours = parse_and_filter(xml_pages, regex)

  # 1. メインページ（最初は NEW のみ表示・ボタンで Updated やすべてに切替可能）
  generate_html(
      papers,
      regex,
      hours,
      "public/index.html",
      default_mode="new",
      show_filter_bar=True,
  )

  # 2. NEW 専用ページ（URL末尾に /new.html をつけて開く用）
  new_only_papers = [p for p in papers if p["is_new"]]
  generate_html(
      new_only_papers,
      regex,
      hours,
      "public/new.html",
      default_mode="all",
      show_filter_bar=False,
  )
