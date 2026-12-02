import datetime
import email.utils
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
    "integrable", "integrability", "rigorous", "inequality", "inequalities",
    "inequaities", "frustration", "flat", "flat-", "SYK", "bound", "bounds",
    "bounded", "analytic", "analytical", "solvable", "soluble", "exact",
    "algebra", "algebras", "algebraic", "supersymmetric", "supersymmetry",
    "SUSY", "conformal", "CFT", "CFTs", "Bethe", "chain", "chains",
    "dissipation", "dissipative", "Lindblad", "scar", "scars", "scarred",
    "Witten", "Kitaev", "Sachdev", "Tachikawa", "Nakayama", "Yamazaki",
    "chaos", "chaotic", "Rydberg", "Majorana", "Fujii", "Morimae", "Tasaki",
    "Zamolodchikov", "Ising", "van der Waals", "magnon", "magnons", "magnet",
    "magnetic", "magnetism", "Tokura", "Nagaosa", "Kawasaki", "Hubbard",
    "topology", "topological", "learning", "quantum", "spin",
]


def normalize_cat(cat):
  return CATEGORY_ALIASES.get(cat, cat)


def build_regex(keywords):
  sorted_kw = sorted(set(keywords), key=len, reverse=True)
  patterns = [
      r"\b" + re.escape(kw) if kw.endswith("-") else r"\b" + re.escape(kw) + r"\b"
      for kw in sorted_kw
  ]
  return re.compile("(" + "|".join(patterns) + ")", re.IGNORECASE)


def _http_get(url, headers, retries=3):
  for attempt in range(retries):
    req = urllib.request.Request(url, headers=headers)
    try:
      with urllib.request.urlopen(req, timeout=60) as res:
        return res.read()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
      print(f"Fetch error ({e}) for {url} (attempt {attempt + 1}/{retries})")
      if attempt == retries - 1:
        raise
      time.sleep(5 * (attempt + 1))


def fetch_arxiv_papers(categories, total_results=750):
  headers = {
      "User-Agent": "Mozilla/5.0 (compatible; ArxivDigestReader/1.0; +https://github.com)",
      "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
  }
  # 1. rss.arxiv.org の統合フィードから全カテゴリーの新着・更新を一括取得
  rss_url = "https://rss.arxiv.org/rss/" + "+".join(categories)
  try:
    return [_http_get(rss_url, headers=headers, retries=3)]
  except Exception as e:
    print(f"RSS fetch failed ({e}); falling back to export.arxiv.org API...")

  # 2. フォールバック: export.arxiv.org API
  cat_query = " OR ".join(f"cat:{c}" for c in categories)
  params = {
      "search_query": cat_query,
      "sortBy": "lastUpdatedDate",
      "sortOrder": "descending",
      "start": "0",
      "max_results": str(total_results),
  }
  api_url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)
  return [_http_get(api_url, headers=headers, retries=3)]


def _extract_hits(title, summary, regex):
  combined = f"{title}\n{summary}"
  hits = regex.findall(combined)
  if not hits:
    return []
  return sorted(set(h.lower() for h in hits), key=lambda x: combined.lower().find(x))


def _resolve_main_cat(raw_main, cats):
  if raw_main in CATEGORIES:
    return raw_main
  matched = [c for c in cats if c in CATEGORIES]
  return min(matched, key=lambda c: CATEGORIES.index(c)) if matched else raw_main


def _parse_rss_feed(root, regex):
  channel = root.find("channel")
  if channel is None:
    return [], "daily RSS"

  pub_text = channel.findtext("pubDate")
  source_label = "daily RSS feed"
  if pub_text:
    try:
      pub_dt = email.utils.parsedate_to_datetime(pub_text.strip())
      source_label = f"RSS feed: {pub_dt.strftime('%Y-%m-%d')}"
    except Exception:
      pass

  matched_papers, seen_ids = [], set()
  for idx, item in enumerate(channel.findall("item")):
    raw_link = (item.findtext("link") or "").strip()
    raw_guid = (item.findtext("guid") or "").strip()
    if "/abs/" in raw_link:
      arxiv_id = raw_link.split("/abs/")[-1].split("v")[0].strip()
    elif "arXiv.org:" in raw_guid:
      arxiv_id = raw_guid.split("arXiv.org:")[-1].split("v")[0].strip()
    else:
      continue
    if not arxiv_id or arxiv_id in seen_ids:
      continue
    seen_ids.add(arxiv_id)

    raw_title = " ".join((item.findtext("title") or "").split())
    title = re.sub(r"\s*\(arXiv:[^)]+\)\s*$", "", raw_title)

    raw_desc = item.findtext("description") or ""
    ann_match = re.search(r"Announce Type:\s*([a-zA-Z-]+)", raw_desc, re.IGNORECASE)
    announce_type = ann_match.group(1).lower() if ann_match else "new"

    abstract_raw = raw_desc.split("Abstract:", 1)[1] if "Abstract:" in raw_desc else raw_desc
    summary = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", abstract_raw)).split())

    unique_hits = _extract_hits(title, summary, regex)
    if not unique_hits:
      continue

    authors = [
        " ".join((el.text or "").split())
        for el in item.findall("{http://purl.org/dc/elements/1.1/}creator")
        if el.text and el.text.strip()
    ]
    cats = [
        normalize_cat(el.text.strip())
        for el in item.findall("category")
        if el.text and el.text.strip()
    ]
    display_cat = _resolve_main_cat(cats[0] if cats else "other", cats)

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
        "is_new": announce_type in ("new", "cross"),
        "updated_ts": -idx,
    })

  return matched_papers, source_label


def _parse_atom_pages(xml_pages, regex):
  ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
  now_utc = datetime.datetime.now(datetime.timezone.utc)
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_jst = now_utc.astimezone(jst).date()
  base_utc = datetime.datetime(
      today_jst.year, today_jst.month, today_jst.day, 17, 0, tzinfo=datetime.timezone.utc
  )
  wd = today_jst.weekday()
  days_back = 4 if wd in (0, 1) else (2 if wd in (2, 3, 4) else wd - 2)
  cutoff = base_utc - datetime.timedelta(days=days_back)
  source_label = f"past {max(0, int((now_utc - cutoff).total_seconds() // 3600))} hours"

  matched_papers, seen_ids = [], set()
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

      updated_dt = datetime.datetime.fromisoformat(updated_el.text.strip().replace("Z", "+00:00"))
      published_dt = datetime.datetime.fromisoformat(published_el.text.strip().replace("Z", "+00:00"))
      if updated_dt < cutoff:
        continue

      title = " ".join(((entry.find("atom:title", ns).text) or "").split())
      summary = " ".join(((entry.find("atom:summary", ns).text) or "").split())
      unique_hits = _extract_hits(title, summary, regex)
      if not unique_hits:
        continue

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
      matched_papers.append({
          "id": arxiv_id,
          "url": f"https://arxiv.org/abs/{arxiv_id}",
          "pdf": f"https://arxiv.org/pdf/{arxiv_id}.pdf",
          "title": title,
          "summary": summary,
          "authors": ", ".join(authors),
          "main_category": _resolve_main_cat(raw_main, cats),
          "categories": list(dict.fromkeys(cats)),
          "hits": unique_hits,
          "is_new": (updated_dt - published_dt).total_seconds() < 86400,
          "updated_ts": updated_dt.timestamp(),
      })

  return matched_papers, source_label


def parse_and_filter(xml_pages, regex):
  if not xml_pages:
    return [], "no data"
  first_root = ET.fromstring(xml_pages[0])
  if first_root.tag == "rss":
    matched_papers, source_label = _parse_rss_feed(first_root, regex)
  else:
    matched_papers, source_label = _parse_atom_pages(xml_pages, regex)

  matched_papers.sort(
      key=lambda p: (
          (0, CATEGORIES.index(p["main_category"])) if p["main_category"] in CATEGORIES else (1, 999),
          -p["updated_ts"],
      )
  )
  return matched_papers, source_label


def highlight_text(text, regex):
  return regex.sub(r"<mark>\1</mark>", html.escape(text))


def generate_html(papers, regex, source_label, output_path, default_mode="new", show_filter_bar=True):
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_str = datetime.datetime.now(jst).strftime("%Y-%m-%d %H:%M JST")
  new_count = sum(1 for p in papers if p["is_new"])
  upd_count = len(papers) - new_count

  nav_links, sections_html = [], []
  for main_cat, group in groupby(papers, key=lambda p: p["main_category"]):
    group_papers = list(group)
    anchor_id = "cat-" + re.sub(r"[^a-zA-Z0-9_-]", "-", main_cat)
    cat_desc = CATEGORY_NAMES.get(main_cat, "")
    heading_label = f"{html.escape(main_cat)} — {html.escape(cat_desc)}" if cat_desc else html.escape(main_cat)

    nav_links.append(
        f'<a class="nav-pill" data-target="{anchor_id}" href="#{anchor_id}">'
        f'{html.escape(main_cat)} <span class="pill-count">({len(group_papers)})</span></a>'
    )

    cards_html = []
    for p in group_papers:
      status = "new" if p["is_new"] else "updated"
      badge = '<span class="badge new">NEW</span>' if p["is_new"] else '<span class="badge upd">Updated</span>'
      cat_tags = " ".join(
          f'<span class="cat {"primary" if c == main_cat else ""}">{html.escape(c)}</span>'
          for c in p["categories"]
      )
      hit_tags = " ".join(f'<span class="kw">{html.escape(k)}</span>' for k in p["hits"])
      cards_html.append(
          f'<div class="card" data-status="{status}">'
          f'<div class="meta">{badge} <a class="arxiv-id" href="{p["url"]}" target="_blank">arXiv:{p["id"]}</a> '
          f'<a class="pdf-link" href="{p["pdf"]}" target="_blank">[PDF]</a> {cat_tags}</div>'
          f'<h3 class="title"><a href="{p["url"]}" target="_blank">{highlight_text(p["title"], regex)}</a></h3>'
          f'<div class="authors">{html.escape(p["authors"])}</div>'
          f'<div class="hits">Matched: {hit_tags}</div>'
          f'<p class="abstract">{highlight_text(p["summary"], regex)}</p></div>'
      )

    sections_html.append(
        f'<section id="{anchor_id}" class="cat-section">'
        f'<h2 class="cat-heading">{heading_label} <span class="cat-count">({len(group_papers)})</span></h2>'
        f'{"".join(cards_html)}</section>'
    )

  filter_bar_html = ""
  if show_filter_bar and papers:
    filter_bar_html = (
        f'<div class="filter-bar">'
        f'<button class="filter-btn" data-filter="new" onclick="setFilter(\'new\')">NEW のみ ({new_count})</button>'
        f'<button class="filter-btn" data-filter="updated" onclick="setFilter(\'updated\')">Updated のみ ({upd_count})</button>'
        f'<button class="filter-btn" data-filter="all" onclick="setFilter(\'all\')">すべて ({len(papers)})</button>'
        f'</div>'
    )

  nav_html = f'<nav class="cat-nav">{"".join(nav_links)}</nav>' if nav_links else ""
  body_content = "\n".join(sections_html) if sections_html else "<p>該当する新着論文はありませんでした。</p>"

  css = (
      'body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;background:#f8f9fa;color:#222;line-height:1.55}'
      'header{border-bottom:2px solid #b31b1b;padding-bottom:12px;margin-bottom:20px}'
      'h1{font-size:1.4rem;margin:0 0 6px 0;color:#b31b1b}.sub{font-size:.9rem;color:#555}'
      '.filter-bar{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}'
      '.filter-btn{background:#fff;border:1px solid #b31b1b;color:#b31b1b;padding:5px 12px;border-radius:6px;font-size:.85rem;font-weight:600;cursor:pointer}'
      '.filter-btn:hover{background:#fdf2f2}.filter-btn.active{background:#b31b1b;color:#fff}'
      '.cat-nav{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}'
      '.nav-pill{background:#fff;border:1px solid #d0d7de;color:#24292f;padding:4px 10px;border-radius:999px;font-size:.82rem;text-decoration:none}'
      '.nav-pill:hover{background:#b31b1b;color:#fff;border-color:#b31b1b}'
      '.cat-section{margin-top:28px}.cat-heading{font-size:1.15rem;color:#b31b1b;border-left:4px solid #b31b1b;padding-left:10px;margin-bottom:14px}'
      '.cat-count{font-size:.9rem;color:#666;font-weight:400}'
      '.card{background:#fff;border:1px solid #e0e0e0;border-radius:6px;padding:16px 20px;margin-bottom:16px;box-shadow:0 1px 2px rgba(0,0,0,.04)}'
      '.meta{font-size:.85rem;margin-bottom:6px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}'
      '.badge{padding:2px 6px;border-radius:4px;font-weight:700;font-size:.75rem}.badge.new{background:#d4edda;color:#155724}.badge.upd{background:#e2e3e5;color:#383d41}'
      '.arxiv-id{font-weight:700;color:#b31b1b;text-decoration:none}.pdf-link{color:#0056b3;text-decoration:none}'
      '.cat{background:#f1f3f5;color:#495057;padding:2px 6px;border-radius:4px;font-size:.78rem}.cat.primary{background:#e7f1ff;color:#004085;font-weight:600}'
      '.title{font-size:1.1rem;margin:6px 0}.title a{color:#111;text-decoration:none}.title a:hover{text-decoration:underline}'
      '.authors{font-size:.88rem;color:#444;margin-bottom:8px}.hits{font-size:.82rem;margin-bottom:10px}'
      '.kw{background:#fff3cd;border:1px solid #ffeeba;color:#856404;padding:1px 6px;border-radius:4px;margin-right:4px;display:inline-block}'
      '.abstract{font-size:.92rem;color:#333;margin:0}mark{background-color:#fff176;padding:0 2px;border-radius:2px}'
  )

  js = (
      "function setFilter(mode){"
      "document.querySelectorAll('.filter-btn').forEach(function(b){b.classList.toggle('active',b.dataset.filter===mode);});"
      "var tot=0;document.querySelectorAll('.cat-section').forEach(function(s){"
      "var vis=0;s.querySelectorAll('.card').forEach(function(c){"
      "var show=(mode==='all')||(c.dataset.status===mode);c.style.display=show?'':'none';if(show)vis++;});"
      "tot+=vis;s.style.display=vis>0?'':'none';"
      "var ce=s.querySelector('.cat-count');if(ce)ce.textContent='('+vis+')';"
      "var p=document.querySelector('.nav-pill[data-target=\"'+s.id+'\"]');"
      "if(p){p.style.display=vis>0?'':'none';var pc=p.querySelector('.pill-count');if(pc)pc.textContent='('+vis+')';}});"
      "var em=document.getElementById('empty-filter-msg');if(em)em.style.display=(tot===0)?'':'none';}"
      f"document.addEventListener('DOMContentLoaded',function(){{if(document.querySelector('.filter-bar'))setFilter('{default_mode}');}});"
  )

  html_doc = (
      f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="UTF-8">\n'
      f'<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
      f'<title>arXiv Daily Digest ({today_str})</title>\n<style>{css}</style>\n</head>\n<body>\n'
      f'<header>\n<h1>arXiv Daily Filtered Digest</h1>\n'
      f'<div class="sub">Generated: {today_str} | Total: <strong>{len(papers)}</strong> '
      f'(NEW: <strong>{new_count}</strong>, Updated: <strong>{upd_count}</strong> | {html.escape(source_label)})</div>\n'
      f'{filter_bar_html}\n{nav_html}\n</header>\n'
      f'<p id="empty-filter-msg" style="display:none;">選択中の条件に該当する論文はありません。</p>\n'
      f'{body_content}\n<script>{js}</script>\n</body>\n</html>\n'
  )

  os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
  with open(output_path, "w", encoding="utf-8") as f:
    f.write(html_doc)


if __name__ == "__main__":
  regex = build_regex(KEYWORDS)
  xml_pages = fetch_arxiv_papers(CATEGORIES)
  papers, label = parse_and_filter(xml_pages, regex)
  generate_html(papers, regex, label, "public/index.html", default_mode="new", show_filter_bar=True)
  new_only = [p for p in papers if p["is_new"]]
  generate_html(new_only, regex, label, "public/new.html", default_mode="all", show_filter_bar=False)
