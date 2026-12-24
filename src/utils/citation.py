"""
citation.py - 文献引用与批量导出（RIS / BibTeX / CSL-JSON / DOI / CSV / GB/T 7714）

兼容数据库文章记录（articles）与文献探索候选记录（explore_hits）。
"""
import csv
import io
import json
import re
from typing import Any


def normalize_doi(value: Any) -> str:
    text = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
        "",
        str(value or "").strip(),
        flags=re.I,
    )
    text = text.rstrip(".,;:。")
    return text if re.fullmatch(r"10\.\d{4,9}/\S+", text) else ""


def _authors_list(a: dict[str, Any]) -> list[str]:
    authors = a.get("authors") or ""
    if isinstance(authors, list):
        out = []
        for x in authors:
            if isinstance(x, dict):
                name = str(x.get("name") or x.get("display_name") or "").strip()
            else:
                name = str(x or "").strip()
            if name:
                out.append(name)
        return out
    return [x.strip() for x in re.split(r"[;,]\s*", str(authors)) if x.strip()]


def _year(a: dict[str, Any]) -> str:
    for src in (a.get("year"), a.get("pub_date"), a.get("created_at")):
        m = re.search(r"(\d{4})", str(src or ""))
        if m:
            return m.group(1)
    return "n.d."


def _cite_key(a: dict[str, Any]) -> str:
    authors = _authors_list(a)
    first = re.sub(r"[^A-Za-z]", "", (authors[0].split()[-1] if authors else "anon")) or "anon"
    year = _year(a)
    if year == "n.d.":
        year = "nd"
    title_words = re.findall(r"[A-Za-z]+", a.get("title") or "")[:2]
    return f"{first.lower()}{year}{''.join(w.lower() for w in title_words)}"


def _unique_cite_key(base: str, used: set[str]) -> str:
    if base not in used:
        used.add(base)
        return base
    idx = 2
    while f"{base}_{idx}" in used:
        idx += 1
    key = f"{base}_{idx}"
    used.add(key)
    return key


def _clean_line(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _bib_escape(text: Any) -> str:
    s = _clean_line(text)
    s = s.replace("\\", "\\textbackslash ")
    for ch in ("{", "}", "&", "%", "#", "$", "_"):
        s = s.replace(ch, "\\" + ch)
    return s


def _paper_tags(a: dict[str, Any], topic_tag: str = "") -> list[str]:
    tags: list[str] = []
    if topic_tag:
        tags.append(topic_tag.strip())
    if a.get("cas_top"):
        tags.append("中科院 TOP")
    if a.get("cas_zone"):
        tags.append(f"中科院 {a['cas_zone']}区")
    if a.get("jcr"):
        tags.append(f"JCR {a['jcr']}")
    if a.get("scu_grade"):
        tags.append(f"川大 {a['scu_grade']}")
    if a.get("impact_factor") not in (None, ""):
        try:
            tags.append(f"IF {float(a['impact_factor']):.1f}")
        except (TypeError, ValueError):
            pass
    if a.get("oa"):
        tags.append("Open Access")
    if a.get("topic"):
        tags.append(str(a["topic"]).strip())
    return list(dict.fromkeys(t for t in tags if t))


def _paper_note(a: dict[str, Any]) -> str:
    parts: list[str] = []
    if a.get("title_zh"):
        parts.append(f"中文标题：{_clean_line(a['title_zh'])}")
    scores = []
    if a.get("score") not in (None, ""):
        scores.append(f"检索分 {a['score']}")
    if a.get("relevance") not in (None, ""):
        scores.append(f"相关分 {a['relevance']}")
    if a.get("ai_score") not in (None, ""):
        scores.append(f"AI分 {a['ai_score']}")
    if scores:
        parts.append(" / ".join(scores))
    if a.get("reason"):
        parts.append(f"筛选依据：{_clean_line(a['reason'])}")
    if a.get("ai_reason"):
        parts.append(f"AI 简评：{_clean_line(a['ai_reason'])}")
    if a.get("abstract_zh"):
        parts.append(f"中文摘要：{_clean_line(a['abstract_zh'])}")
    return " | ".join(parts)


def _paper_url(a: dict[str, Any], doi: str) -> str:
    url = str(a.get("url") or "").strip()
    if url:
        return url
    return f"https://doi.org/{doi}" if doi else ""


def format_bibtex(
    a: dict[str, Any],
    *,
    cite_key: str | None = None,
    include_abstract: bool = False,
    include_notes: bool = False,
    include_tags: bool = False,
    topic_tag: str = "",
) -> str:
    key = cite_key or _cite_key(a)
    authors = " and ".join(_authors_list(a)) or "Unknown"
    doi = normalize_doi(a.get("doi"))
    url = _paper_url(a, doi)
    lines = [
        f"@article{{{key},",
        f"  title = {{{_bib_escape(a.get('title') or 'Untitled')}}},",
        f"  author = {{{_bib_escape(authors)}}},",
        f"  journal = {{{_bib_escape(a.get('journal') or '')}}},",
        f"  year = {{{_year(a)}}},",
    ]
    if doi:
        lines.append(f"  doi = {{{doi}}},")
    if url:
        lines.append(f"  url = {{{url}}},")
    if include_abstract:
        abstract = _clean_line(a.get("abstract"))
        if abstract:
            lines.append(f"  abstract = {{{_bib_escape(abstract)}}},")
    if include_tags:
        tags = _paper_tags(a, topic_tag=topic_tag)
        if tags:
            lines.append(f"  keywords = {{{_bib_escape(', '.join(tags))}}},")
    if include_notes:
        note = _paper_note(a)
        if note:
            lines.append(f"  note = {{{_bib_escape(note)}}},")
    lines.append("}")
    return "\n".join(lines)


def format_ris(
    a: dict[str, Any],
    *,
    include_abstract: bool = False,
    include_notes: bool = False,
    include_tags: bool = False,
    topic_tag: str = "",
) -> str:
    doi = normalize_doi(a.get("doi"))
    url = _paper_url(a, doi)
    lines = ["TY  - JOUR", f"TI  - {_clean_line(a.get('title') or 'Untitled')}"]
    for author in _authors_list(a):
        lines.append(f"AU  - {_clean_line(author)}")
    if a.get("journal"):
        j = _clean_line(a["journal"])
        lines.append(f"JO  - {j}")
        lines.append(f"T2  - {j}")
    year = _year(a)
    if year != "n.d.":
        lines.append(f"PY  - {year}")
    if a.get("pub_date") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(a["pub_date"])):
        lines.append(f"DA  - {str(a['pub_date']).replace('-', '/')}")
    if doi:
        lines.append(f"DO  - {doi}")
    if url:
        lines.append(f"UR  - {url}")
    if include_abstract:
        abstract = _clean_line(a.get("abstract"))
        if abstract:
            lines.append(f"AB  - {abstract}")
    if include_tags:
        for tag in _paper_tags(a, topic_tag=topic_tag):
            lines.append(f"KW  - {_clean_line(tag)}")
    if include_notes:
        note = _paper_note(a)
        if note:
            lines.append(f"N1  - {note}")
    lines.append("ER  - ")
    return "\n".join(lines)


def format_csl_item(
    a: dict[str, Any],
    item_id: str,
    *,
    include_abstract: bool = True,
    include_notes: bool = True,
    include_tags: bool = True,
    topic_tag: str = "",
) -> dict[str, Any]:
    doi = normalize_doi(a.get("doi"))
    url = _paper_url(a, doi)
    item: dict[str, Any] = {
        "id": item_id,
        "type": "article-journal",
        "title": _clean_line(a.get("title") or "Untitled"),
    }
    authors = _authors_list(a)
    if authors:
        csl_authors = []
        for name in authors:
            parts = name.split()
            if len(parts) >= 2:
                csl_authors.append({"family": parts[-1], "given": " ".join(parts[:-1])})
            else:
                csl_authors.append({"literal": name})
        item["author"] = csl_authors
    if a.get("journal"):
        item["container-title"] = _clean_line(a["journal"])
    year = _year(a)
    if year != "n.d.":
        item["issued"] = {"date-parts": [[int(year)]]}
    if doi:
        item["DOI"] = doi
    if url:
        item["URL"] = url
    if include_abstract:
        abstract = _clean_line(a.get("abstract"))
        if abstract:
            item["abstract"] = abstract
    notes: list[str] = []
    if include_notes:
        note = _paper_note(a)
        if note:
            notes.append(note)
    if include_tags:
        tags = _paper_tags(a, topic_tag=topic_tag)
        if tags:
            item["keyword"] = ", ".join(tags)
    if notes:
        item["note"] = " | ".join(notes)
    return item


def _csv_safe(value: Any) -> Any:
    """Neutralize Excel/spreadsheet formula injection on untrusted string cells."""
    if not isinstance(value, str) or not value:
        return value
    first = value[0]
    if first in ("=", "+", "@", "\t", "\r") or (
        first == "-" and not re.match(r"^-\d+(?:\.\d+)?$", value)
    ):
        return "'" + value
    return value


def _safe_filename(prefix: str, ext: str) -> str:
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(prefix or "papers")).strip("_")[:48] or "papers"
    return f"{slug}.{ext}"


def export_papers(
    papers: list[dict[str, Any]],
    fmt: str = "ris",
    *,
    include_abstract: bool = True,
    include_notes: bool = True,
    include_tags: bool = True,
    only_with_doi: bool = False,
    doi_style: str = "plain",
    doi_sep: str = "newline",
    topic_tag: str = "",
    filename_prefix: str = "papers",
) -> dict[str, Any]:
    fmt = str(fmt or "ris").strip().lower()
    if fmt not in {"ris", "bibtex", "csljson", "doi", "csv"}:
        raise ValueError("导出格式必须是 ris、bibtex、csljson、doi 或 csv")
    if doi_style not in {"plain", "url", "markdown"}:
        raise ValueError("DOI 导出样式无效")
    if doi_sep not in {"newline", "comma", "semicolon"}:
        raise ValueError("DOI 分隔符无效")

    total = len(papers)
    selected: list[dict[str, Any]] = []
    skipped_no_doi = 0
    for p in papers:
        doi = normalize_doi(p.get("doi"))
        if (fmt == "doi" or only_with_doi) and not doi:
            skipped_no_doi += 1
            continue
        selected.append(p)

    if fmt == "doi":
        seen_doi: set[str] = set()
        tokens: list[str] = []
        for p in selected:
            doi = normalize_doi(p.get("doi"))
            key = doi.lower()
            if not doi or key in seen_doi:
                continue
            seen_doi.add(key)
            if doi_style == "url":
                tokens.append(f"https://doi.org/{doi}")
            elif doi_style == "markdown":
                title = _clean_line(p.get("title") or doi)
                tokens.append(f"- [{title}](https://doi.org/{doi}) (`{doi}`)")
            else:
                tokens.append(doi)
        sep = "\n" if (doi_sep == "newline" or doi_style == "markdown") else (", " if doi_sep == "comma" else "; ")
        ext = "md" if doi_style == "markdown" else "txt"
        mime = "text/markdown; charset=utf-8" if ext == "md" else "text/plain; charset=utf-8"
        return dict(
            content=sep.join(tokens),
            ext=ext,
            mime=mime,
            filename=_safe_filename(f"{filename_prefix}_dois", ext),
            exported=len(tokens),
            skipped_no_doi=skipped_no_doi,
            total=total,
        )

    if fmt == "ris":
        body = "\n\n".join(
            format_ris(
                p,
                include_abstract=include_abstract,
                include_notes=include_notes,
                include_tags=include_tags,
                topic_tag=topic_tag,
            )
            for p in selected
        )
        return dict(
            content=body,
            ext="ris",
            mime="application/x-research-info-systems; charset=utf-8",
            filename=_safe_filename(filename_prefix, "ris"),
            exported=len(selected),
            skipped_no_doi=skipped_no_doi,
            total=total,
        )

    if fmt == "bibtex":
        used: set[str] = set()
        body = "\n\n".join(
            format_bibtex(
                p,
                cite_key=_unique_cite_key(_cite_key(p), used),
                include_abstract=include_abstract,
                include_notes=include_notes,
                include_tags=include_tags,
                topic_tag=topic_tag,
            )
            for p in selected
        )
        return dict(
            content=body,
            ext="bib",
            mime="application/x-bibtex; charset=utf-8",
            filename=_safe_filename(filename_prefix, "bib"),
            exported=len(selected),
            skipped_no_doi=skipped_no_doi,
            total=total,
        )

    if fmt == "csljson":
        used = set()
        items = [
            format_csl_item(
                p,
                _unique_cite_key(_cite_key(p), used),
                include_abstract=include_abstract,
                include_notes=include_notes,
                include_tags=include_tags,
                topic_tag=topic_tag,
            )
            for p in selected
        ]
        return dict(
            content=json.dumps(items, ensure_ascii=False, indent=2),
            ext="json",
            mime="application/json; charset=utf-8",
            filename=_safe_filename(f"{filename_prefix}_zotero", "json"),
            exported=len(items),
            skipped_no_doi=skipped_no_doi,
            total=total,
        )

    # CSV (UTF-8 BOM)
    buf = io.StringIO()
    cols = [
        "rank", "doi", "doi_url", "title", "title_zh", "authors", "journal", "year",
        "cas_zone", "jcr", "scu_grade", "impact_factor", "citations", "score", "ai_score", "oa",
    ]
    if include_abstract:
        cols.extend(["abstract", "abstract_zh"])
    if include_notes:
        cols.append("note")
    cols.append("url")
    writer = csv.writer(buf)
    writer.writerow(cols)
    for idx, p in enumerate(selected, 1):
        doi = normalize_doi(p.get("doi"))
        row = [
            p.get("rank") or idx,
            doi,
            f"https://doi.org/{doi}" if doi else "",
            _clean_line(p.get("title")),
            _clean_line(p.get("title_zh")),
            "; ".join(_authors_list(p)),
            _clean_line(p.get("journal")),
            "" if _year(p) == "n.d." else _year(p),
            p.get("cas_zone") or "",
            p.get("jcr") or "",
            p.get("scu_grade") or "",
            p.get("impact_factor") if p.get("impact_factor") is not None else "",
            p.get("citations") if p.get("citations") is not None else "",
            p.get("score") if p.get("score") is not None else (p.get("relevance") if p.get("relevance") is not None else ""),
            p.get("ai_score") if p.get("ai_score") is not None else "",
            "yes" if p.get("oa") else "",
        ]
        if include_abstract:
            row.extend([_clean_line(p.get("abstract")), _clean_line(p.get("abstract_zh"))])
        if include_notes:
            row.append(_paper_note(p))
        row.append(_paper_url(p, doi))
        writer.writerow([_csv_safe(cell) for cell in row])
    return dict(
        content="\ufeff" + buf.getvalue(),
        ext="csv",
        mime="text/csv; charset=utf-8",
        filename=_safe_filename(filename_prefix, "csv"),
        exported=len(selected),
        skipped_no_doi=skipped_no_doi,
        total=total,
    )


def format_gbt7714(a: dict[str, Any]) -> str:
    """GB/T 7714-2015 顺序编码制：作者. 题名[J]. 刊名, 年, 卷(期): 页码."""
    authors = _authors_list(a)
    if len(authors) > 3:
        author_str = ", ".join(authors[:3]) + ", 等"
    else:
        author_str = ", ".join(authors) or "佚名"
    year = _year(a)
    parts = [f"{author_str}. {a.get('title') or '无题'}[J]. {a.get('journal') or ''}, {year}"]
    if a.get("doi"):
        parts.append(f"DOI: {a['doi']}")
    return ". ".join(parts) + "."


def format_article_citation(a: dict[str, Any], fmt: str = "bibtex") -> str:
    fmt = (fmt or "bibtex").lower()
    if fmt == "ris":
        return format_ris(a)
    if fmt == "gbt" or fmt == "gbt7714":
        return format_gbt7714(a)
    if fmt == "bibtex":
        return format_bibtex(a)
    raise ValueError(f"不支持的引用格式: {fmt}")
