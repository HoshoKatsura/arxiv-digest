import datetime
import html
from itertools import groupby
import os
import re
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

# arXiv のエイリアス正規化マップ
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


def fetch_arxiv_papers(categories, max_results=1000):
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
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_jst = now_utc.astimezone(jst).date()

  # arXiv の締切（14:00 ET = 18:00/19:00 UTC）より余裕を持たせた 17:00 UTC を基準に固定
  base_utc = datetime.datetime(
      today_jst.year,
      today_jst.month,
      today_jst.day,
      17,
      0,
      tzinfo=datetime.timezone.utc,
  )
  wd = today_jst.weekday()  # 0:月, 1:火, 2:水, 3:木, 4:金, 5:土, 6:日

  if wd in (0, 1):
    # 月曜は前週木曜 17:00 UTC、火曜は前週金曜 17:00 UTC
    cutoff = base_utc - datetime.timedelta(days=4)
  elif wd in (2, 3, 4):
    # 水・木・金はそれぞれ 2日前（月・火・水）の 17:00 UTC
    cutoff = base_utc - datetime.timedelta(days=2)
  else:
    # 土・日に手動実行した場合は金曜公開分（直前の水曜 17:00 UTC）を対象にする
    cutoff = base_utc - datetime.timedelta(days=wd - 2)

  lookback_hours = max(0, int((now_utc - cutoff).total_seconds() // 3600))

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
    cats = [
        normalize_cat(c.attrib["term"])
        for c in entry.findall("atom:category", ns)
    ]

    primary_el = entry.find("arxiv:primary_category", ns)
    raw_main = (
        normalize_cat(primary_el.attrib["term"])
        if primary_el is not None
        else (cats[0] if cats else "other")
    )

    # 主カテゴリーが監視リストにあればそれを採用し、なければリスト内の該当カテゴリーのうち定義順が最上位のものを採用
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

  # 1. CATEGORIES の定義順、2. 同一カテゴリー内は新しい順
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


def generate_html(papers, regex, lookback_hours, output_path):
  jst = datetime.timezone(datetime.timedelta(hours=9))
  today_str = datetime.datetime.now(jst).strftime("%Y-%m-%d %H:%M JST")

  nav_links = []
  sections_html = []

  for main_cat, group in groupby(papers, key=lambda p: p["main_category"]):
    group_papers = list(group)
    anchor_id = "cat-" + re.sub(r"[^a-zA-Z0-9_-]", "-", main_cat)
    cat_desc = CATEGORY_NAMES.get(main_cat, "")
    heading_label = (
        f"{html
