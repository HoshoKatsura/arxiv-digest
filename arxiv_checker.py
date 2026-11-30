import datetime
import html
from itertools import groupby
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# 並べ替え順もこのリストの定義順になります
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


def fetch_arxiv_papers(categories, max_results=400):
  cat_query = " OR ".join(f"cat:{c}" for c in categories)
  params = {
      "search_query": cat_query,
      "sortBy": "lastUpdatedDate",
      "sortOrder": "descending",
      "max_results": str(max_results),
  }
  url = "http://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)
  req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
  with urllib.request.urlopen(req, timeout=30) as res:
    return res.read()


def parse_and_filter(xml_data, regex):
  ns = {
      "atom": "http://www.w3.org/2005/Atom",
      "arxiv": "http://arxiv.org/schemas/atom",
  }
  root = ET.fromstring(xml_data)

  now_utc = datetime.datetime.now(datetime.timezone.utc)
  weekday = now_utc.weekday()
  lookback_hours = 76 if weekday in (0, 1) else 28
  cutoff = now_utc - datetime.timedelta(hours=lookback_hours)

  matched_papers = []
  seen_ids = set()

  for entry in root.findall("atom:entry", ns):
    raw_id = entry.find("atom:id", ns).text.strip()
    arxiv_id = raw_id.split("/abs/")[-1].split("v")[0]
    if arxiv_id in seen_ids:
      continue
    seen_ids.add(arxiv_id)

    updated_str = entry.find("atom:updated", ns).text.strip()
    published_str = entry.find("atom:published", ns).text.strip()
    updated_dt = datetime.datetime.fromisoformat(
        updated_str.replace("Z", "+00:00")
    )
    published_dt = datetime.datetime.fromisoformat(
        published_str.replace("Z", "+00:00")
    )

    if updated_dt < cutoff:
      continue

    title = " ".join(entry.find("atom:title", ns).text.split())
    summary = " ".join(entry.find("atom:summary", ns).text.split())
    combined_text = f"{title}\n{summary}"

    hits = regex.findall(combined_text)
    if not hits:
      continue

    unique_hits = sorted(
        set(h.lower() for h in hits), key=lambda x: combined_text.lower().find(x)
    )
    authors = [
        a.find("atom:name", ns).text.strip()
        for a in entry.findall("atom:author", ns)
    ]
    cats = [c.attrib["term"] for c in entry.findall("atom:category", ns)]

    # Main Category (primary_category) を取得
    primary_el = entry.find("arxiv:primary_category", ns)
    if primary_el is not None:
      main_cat = primary_el.attrib["term"]
    else:
      main_cat = cats[0] if cats else "other"

    is_new = (updated_dt - published_dt).total_seconds() < 86400

    matched_papers.append({
        "id": arxiv_id,
        "url": f"https://arxiv.org/abs/{arxiv_id}",
        "pdf": f"https://arxiv.org/pdf/{arxiv_id}.pdf",
        "title": title,
        "summary": summary,
        "authors": ", ".join(authors),
        "main_category": main_cat,
        "categories": cats,
        "hits": unique_hits,
        "is_new": is_new,
    })

  # CATEGORIES の定義順でソート（リスト外のカテゴリーは末尾へ）
  def sort_key(paper):
    cat = paper["main_category"]
    if cat in CATEGORIES:
      return (0, CATEGORIES.index(cat))
    return (1, cat)

  matched_papers.sort(key=sort_key)
  return matched_papers, lookback_hours


def highlight_text(text, regex):
  escaped = html.escape(text)
  return regex.sub(r"<mark>\1</mark>", escaped)


def generate_html(papers, regex, lookback_hours, output_path):
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_str = datetime.datetime.now(jst).strftime("%Y-%m-%d %H:%M JST")

  nav_links = []
  sections_html = []

  # main_category ごとにグループ化してHTMLを生成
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
        f'<a class="nav-pill" href="#{anchor_id}">{html.escape(main_cat)}'
        f" ({len(group_papers)})</a>"
    )

    cards_html = []
    for p in group_papers:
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
            <div class="card">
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
    <div class="sub">Generated: {today_str} | Found: <strong>{len(papers)}</strong> papers (past {lookback_hours} hours)</div>
    {nav_html}
</header>
{body_content}
</body>
</html>
"""
  os.makedirs(os.path.dirname(output_path), exist_ok=True)
  with open(output_path, "w", encoding="utf-8") as f:
    f.write(html_doc)


if __name__ == "__main__":
  regex = build_regex(KEYWORDS)
  xml_data = fetch_arxiv_papers(CATEGORIES)
  papers, hours = parse_and_filter(xml_data, regex)
  generate_html(papers, regex, hours, "public/index.html")
