"""Public publisher and OA abstract fallback. No cookies, proxy or stored full text."""

import html
import ipaddress
import re
import socket
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import certifi
import urllib3
from bs4 import BeautifulSoup

from core.rate_limiter import get_domain_limiter
from fetchers.oa_fetcher import looks_truncated_abstract

_PDF_LOCK = threading.Lock()
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_TRUSTED_PUBLISHER_HOSTS = frozenset(
    {
        "doi.org",
        "dx.doi.org",
        "linkinghub.elsevier.com",
        "www.sciencedirect.com",
        "pubs.acs.org",
        "pubs.rsc.org",
        "link.springer.com",
        "onlinelibrary.wiley.com",
        "www.nature.com",
        "science.org",
        "www.science.org",
        "www.tandfonline.com",
        "ieeexplore.ieee.org",
        "dl.acm.org",
        "www.mdpi.com",
        "academic.oup.com",
        "www.cell.com",
        "www.jbc.org",
        "www.pnas.org",
        "pubs.aip.org",
        "www.frontiersin.org",
        "journals.plos.org",
    }
)
_PII_PATTERN = re.compile(
    r"S(?:[0-9]{4}-[0-9]{4}\([0-9]{2}\)[0-9]{5}-[0-9A-Z]|[0-9A-Z]{10,24})"
)


class Unavailable(Exception):
    pass


def _elsevier_canonical(parts, host):
    if host != "linkinghub.elsevier.com":
        return None
    match = re.fullmatch(r"/retrieve/pii/([^/]+)/?", parts.path)
    if not match or not _PII_PATTERN.fullmatch(match[1]):
        return None
    return (
        "https://www.sciencedirect.com/science/article/abs/pii/"
        + quote(match[1], safe="()-")
    )


def _download(url, limit, trusted_hosts=None):
    deadline = time.monotonic() + 20
    for _ in range(6):
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port not in (443, None)
            or "%" in parts.hostname
            or "\\" in url
        ):
            raise Unavailable("链接不受支持")
        try:
            host = parts.hostname.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise Unavailable("链接不受支持")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise Unavailable("链接不受支持")
        if trusted_hosts is not None and host in trusted_hosts:
            canonical = _elsevier_canonical(parts, host)
            if canonical:
                url = canonical
                parts = urlsplit(url)
                host = parts.hostname
                if host not in trusted_hosts:
                    raise Unavailable("链接不受支持")
        addresses = [
            ipaddress.ip_address(x[4][0])
            for x in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        ]
        if not addresses:
            raise Unavailable("地址非公网")
        # A TUN resolver may synthesize A records but return public AAAA records.
        allow_fake = trusted_hosts is not None and host in trusted_hosts
        if any(
            not (allow_fake and ip in _FAKE_IP_NETWORK)
            and (not ip.is_global or ip.is_multicast or ip.is_reserved)
            for ip in addresses
        ):
            raise Unavailable("地址非公网")
        if time.monotonic() > deadline or not get_domain_limiter().acquire(
            url, timeout=4
        ):
            raise Unavailable("超时或限流")
        # Pin the validated address while retaining TLS SNI and hostname checks.
        ip = min(addresses, key=lambda x: x.version)
        with urllib3.HTTPSConnectionPool(
            str(ip),
            server_hostname=host,
            assert_hostname=host,
            cert_reqs="CERT_REQUIRED",
            ca_certs=certifi.where(),
            timeout=urllib3.Timeout(connect=4, read=6),
        ) as pool:
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            with pool.urlopen(
                "GET",
                path,
                redirect=False,
                retries=False,
                preload_content=False,
                headers={
                    "Host": host,
                    "Accept-Encoding": "identity",
                    "User-Agent": "DailyPaperDigest/1.0",
                },
            ) as response:
                if response.status in (
                    301,
                    302,
                    303,
                    307,
                    308,
                ) and response.headers.get("Location"):
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status != 200:
                    raise Unavailable(f"HTTP {response.status}")
                if int(response.headers.get("Content-Length") or 0) > limit:
                    raise Unavailable("文件过大")
                body = bytearray()
                for block in response.stream(65536, decode_content=False):
                    if len(body) + len(block) > limit or time.monotonic() > deadline:
                        raise Unavailable("文件过大或超时")
                    body.extend(block)
                return bytes(body)
    raise Unavailable("重定向次数过多")


def _norm(text):
    return re.sub(r"[\W_]+", "", html.unescape(text or "").casefold())


def _clean(text):
    text = re.sub(r"^abstract\b[\s:.-]*", "", " ".join(text.split()), flags=re.I)
    if 80 <= len(text) <= 20000 and not looks_truncated_abstract(text):
        return text
    return ""


def _noise_marker(node):
    values = []
    for attr in ("class", "id", "aria-label"):
        value = node.get(attr)
        if isinstance(value, (list, tuple)):
            values.extend(str(item) for item in value)
        elif value:
            values.append(str(value))
    marker = " ".join(values).lower()
    return "graphical" in marker or "highlight" in marker


def _inside_noise(node, stop):
    current = node
    while current is not None:
        if getattr(current, "name", None) in ("figure", "figcaption"):
            return True
        if hasattr(current, "get") and _noise_marker(current):
            return True
        if current is stop:
            break
        current = current.parent
    return False


def _html(data, doi, title):
    soup = BeautifulSoup(data, "html.parser")
    meta = {}
    for tag in soup.select("meta[content]"):
        name = (tag.get("name") or tag.get("property") or "").lower()
        meta.setdefault(name, tag["content"].strip())
    observed = meta.get("citation_doi") or meta.get("dc.identifier.doi")
    if observed:
        if (
            re.sub(r"^(?:https?://(?:dx\.)?doi.org/|doi:\s*)", "", observed.lower())
            != doi
        ):
            return ""
    else:
        key = _norm(title)
        if len(key) < 15 or key not in [
            _norm(meta.get(k)) for k in ("citation_title", "dc.title", "og:title")
        ]:
            return ""
    for node in soup.select(
        "section.abstract, .abstractSection, #Abs1-content, div.abstract, div.Abstracts, #abstract, "
        '.abstract-content, section[class*="abstract"]'
    ):
        if _noise_marker(node):
            continue
        paragraphs = node.find_all("p")
        text = _clean(
            " ".join(
                p.get_text(" ", strip=True)
                for p in paragraphs
                if not _inside_noise(p, node)
            )
        )
        if text:
            return text
    for key in ("citation_abstract", "dc.description.abstract", "dcterms.abstract", "dc.description"):
        text = _clean(
            BeautifulSoup(meta.get(key, ""), "html.parser").get_text(" ", strip=True)
        )
        if text:
            return text
    return ""


def _pdf(data, doi, title):
    if not data.startswith(b"%PDF-"):
        return ""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    with _PDF_LOCK, fitz.open(stream=data, filetype="pdf") as doc:
        first = doc[0].get_text()
        text = first + ("\n" + doc[1].get_text() if len(doc) > 1 else "")
    key = _norm(title)
    if not (len(key) >= 15 and key in _norm(first)) and not re.search(
        re.escape(doi) + r"(?=$|[\s,;)\]])", first.lower()
    ):
        return ""
    match = re.search(
        r"(?im)^\s*abstract\b[.:\s—–-]*(.{80,20000}?)"
        r"(?=^\s*(?:(?:1|I)\.?\s*)?(?:key\s*words?|introduction|background)\b)",
        text,
        re.S,
    )
    return _clean(match[1]) if match else ""


def lookup(paper: dict, oa_pdf: str = "") -> dict:
    result = dict(abstract="", abstract_source="", abstract_url="", errors=[])
    doi = (paper.get("doi") or "").strip().lower()
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        result["errors"].append("缺少有效 DOI")
        return result
    link = "https://doi.org/" + quote(doi, safe="/")
    for label, url, parser, limit, trusted_hosts in [
        ("出版社网页", link, _html, 4 << 20, _TRUSTED_PUBLISHER_HOSTS),
        ("开放 PDF", oa_pdf, _pdf, 15 << 20, None),
    ]:
        if not url:
            continue
        try:
            abstract = parser(
                _download(url, limit, trusted_hosts=trusted_hosts),
                doi,
                paper.get("title", ""),
            )
            if abstract:
                result.update(
                    abstract=abstract,
                    abstract_source=label,
                    abstract_url=link if urlsplit(url).query else url,
                )
                break
            result["errors"].append(label + "未找到可核实的摘要")
        except Unavailable as exc:
            result["errors"].append(f"{label}：{exc}")
        except Exception as exc:
            result["errors"].append(f"{label}：{type(exc).__name__}")
    return result
