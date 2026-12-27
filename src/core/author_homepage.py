"""Safe, explicit-only HTTPS homepage fetcher for author profiles.

Only public HTTPS (port 443) pages are allowed.  DNS answers are validated and
one validated IP is pinned into a direct TLS socket so a second DNS lookup can
never redirect the request to an internal address.  Redirects are revalidated
one by one, responses are bounded, and compression bombs are rejected.
"""
from __future__ import annotations

import http.client
from collections.abc import Iterator
import ipaddress
import json
import re
import socket
import ssl
import time
import zlib
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

MAX_URL_LENGTH = 2000
MAX_REDIRECTS = 3
MAX_COMPRESSED_BYTES = 1024 * 1024
MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 100000
TIMEOUT_TOTAL = 10.0
TIMEOUT_STEP = 5.0
_FAKE_IPV4 = ipaddress.ip_network("198.18.0.0/15")

_SENSITIVE_QUERY = re.compile(
    r"(?:^|_|-)(?:token|key|apikey|api_key|secret|password|passwd|pwd|auth|"
    r"authorization|session|sessionid|sid|cookie|sig|signature|credential|"
    r"credentials|login|ticket|sso|access_token|refresh_token|code)(?:$|_|-)",
    re.I,
)
_BLOCKED_HOST_SUFFIXES = (
    ".local", ".localhost", ".internal", ".localdomain", ".home.arpa",
    ".lan", ".intranet", ".corp", ".private",
)
_BLOCKED_HOSTS = {
    "localhost", "metadata", "metadata.google.internal", "metadata.goog",
    "instance-data", "instance-data.ec2.internal",
}
_IPV4_BLOCKED = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
)
_IPV6_BLOCKED = (
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
    "2001:db8::/32", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16",
    "2001::/32",
)
_TEXT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class HomepageError(Exception):
    """A safe, user-facing homepage fetch failure (never contains secrets)."""


class _ConnectionFailure(HomepageError):
    """Transport failure before a usable HTTP response, eligible for failover."""


def _is_sensitive_query(query: str) -> bool:
    if not query:
        return False
    try:
        pairs = parse_qsl(query, keep_blank_values=True)
    except ValueError:
        return True
    for key, value in pairs:
        if _SENSITIVE_QUERY.search(key or ""):
            return True
        # Long opaque values or embedded credentials in queries are refused.
        if len(value or "") > 300 or "@" in (value or "") and "://" in (value or ""):
            return True
    return False


def validate_url(url: str) -> str:
    """Return a normalized HTTPS-443 URL or raise HomepageError."""
    raw = str(url or "").strip()
    if not raw or len(raw) > MAX_URL_LENGTH:
        raise HomepageError("主页地址为空或过长")
    if any(ord(ch) < 32 or ch.isspace() for ch in raw) or "#" in raw:
        raise HomepageError("主页地址包含不允许的字符或片段")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise HomepageError("主页地址格式无效") from None
    if parts.scheme.lower() != "https":
        raise HomepageError("仅允许访问 HTTPS 主页")
    if parts.username is not None or parts.password is not None:
        raise HomepageError("主页地址不能包含凭据")
    if port not in (None, 443):
        raise HomepageError("主页仅允许使用 HTTPS 默认端口 443")
    host = (parts.hostname or "").strip().lower()
    if not host or "%" in host:
        raise HomepageError("主页域名无效")
    try:
        ascii_host = host.rstrip(".").encode("idna").decode("ascii")
    except Exception:
        raise HomepageError("主页域名无效") from None
    if not ascii_host or len(ascii_host) > 253:
        raise HomepageError("主页域名无效")
    if ascii_host in _BLOCKED_HOSTS or ascii_host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise HomepageError("不允许访问本机或内网地址")
    # Reject alternate IPv4 notations (decimal/octal/hex) and bare IP literals
    # unless they are canonical public addresses.
    try:
        literal = ipaddress.ip_address(ascii_host)
    except ValueError:
        literal = None
    if literal is not None:
        _validate_public_ip(str(literal))
    else:
        if "." not in ascii_host:
            raise HomepageError("主页域名必须是公开域名")
        labels = ascii_host.split(".")
        if all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", label) for label in labels):
            raise HomepageError("主页域名格式无效")
        if re.fullmatch(r"[0-9.]+", ascii_host):
            raise HomepageError("主页域名格式无效")
    if _is_sensitive_query(parts.query):
        raise HomepageError("主页地址查询参数包含敏感信息")
    path = parts.path or "/"
    if "\\" in path or any(ord(ch) < 32 for ch in path + parts.query):
        raise HomepageError("主页地址格式无效")
    host_for_url = f"[{ascii_host}]" if ":" in ascii_host else ascii_host
    return urlunsplit(("https", host_for_url, path, parts.query, ""))


def _validate_public_ip(value: str) -> str:
    text = str(value or "").strip()
    if not text or "%" in text:
        raise HomepageError("不允许访问本机或内网地址")
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        raise HomepageError("不允许访问本机或内网地址") from None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            raise HomepageError("不允许访问保留地址")
        else:
            for net in _IPV6_BLOCKED:
                if ip in ipaddress.ip_network(net):
                    raise HomepageError("不允许访问本机或内网地址")
    if isinstance(ip, ipaddress.IPv4Address):
        if ip in _FAKE_IPV4:
            raise HomepageError("域名解析到了保留地址，请复制公开主页正文并选择「解析粘贴内容」")
        for net in _IPV4_BLOCKED:
            if ip in ipaddress.ip_network(net):
                raise HomepageError("不允许访问本机或内网地址")
    if (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
        raise HomepageError("不允许访问本机或内网地址")
    return str(ip)


def _lookup_public_a(host: str, timeout: float) -> list[str]:
    """Recheck a synthetic TUN answer. Never send the page URL or follow redirects."""
    resolver = "dns.alidns.com" if host.endswith(".cn") else "dns.google"
    conn = http.client.HTTPSConnection(resolver, timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request("GET", "/resolve?" + urlencode({"name": host, "type": "A"}),
                     headers={"Accept": "application/dns-json", "Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            return []
        body = response.read(65537)
        if len(body) > 65536:
            return []
        data = json.loads(body)
        if data.get("Status") != 0 or data.get("TC"):
            return []
        question = data.get("Question")
        if isinstance(question, list) and len(question) == 1:
            question = question[0]
        if (not isinstance(question, dict) or question.get("type") != 1
                or question.get("name", "").rstrip(".").lower() != host):
            return []
        # Follow only the queried name's CNAME chain inside this answer.
        name = host
        for _ in range(10):
            records = [r for r in data.get("Answer", []) if r.get("name", "").rstrip(".").lower() == name]
            aliases = [r["data"].rstrip(".").lower() for r in records if r.get("type") == 5]
            addresses = [str(ipaddress.IPv4Address(r["data"])) for r in records if r.get("type") == 1]
            if not aliases:
                return addresses
            if len(aliases) != 1 or addresses:
                return []
            name = aliases[0]
        return []
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return []
    finally:
        conn.close()


def _public_endpoints(host: str, deadline: float | None) -> Iterator[tuple[str, float]]:
    """Validate each answer set before connecting. Resolve synthetic A records lazily."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except Exception:
        raise HomepageError("无法解析主页域名") from None
    if not infos:
        raise HomepageError("无法解析主页域名")
    addresses: list[str] = []
    synthetic = False
    for info in infos:
        try:
            sockaddr = info[4]
            raw_ip = str(sockaddr[0])
        except Exception:
            raise HomepageError("无法解析主页域名") from None
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            raise HomepageError("无法解析主页域名") from None
        if ip in _FAKE_IPV4:
            synthetic = True
            continue
        checked = _validate_public_ip(raw_ip)
        if checked not in addresses:
            addresses.append(checked)
    addresses.sort(key=lambda value: ":" in value)
    # Leave time for a second route if a dual-stack site has broken IPv6.
    retry_ipv4 = synthetic and not any(":" not in addr for addr in addresses)
    addresses = addresses[:4]
    for i, addr in enumerate(addresses):
        yield addr, 2.0 if retry_ipv4 or i + 1 < len(addresses) else TIMEOUT_STEP
    if retry_ipv4:
        if (not re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z][a-z0-9-]{1,62}", host)
                or host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_HOST_SUFFIXES)):
            raise HomepageError("主页域名无效")
        remaining = min(3.0, deadline - time.monotonic()) if deadline is not None else 3.0
        if remaining <= 0:
            raise HomepageError("主页获取超时")
        fallback = list(dict.fromkeys(_validate_public_ip(value) for value in _lookup_public_a(host, remaining)))
        if not fallback:
            raise HomepageError("代理返回了虚拟地址，公网解析未成功，请复制公开主页正文并选择「解析粘贴内容」")
        fallback = fallback[:4]
        for i, addr in enumerate(fallback):
            yield addr, 2.0 if i + 1 < len(fallback) else TIMEOUT_STEP
    elif not addresses:
        raise HomepageError("无法解析主页域名")


def resolve_public_ip(host: str, *, deadline: float | None = None) -> str:
    return next(_public_endpoints(host, deadline))[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, ip, port=443, timeout=TIMEOUT_STEP, context=None):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_ip = ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            try:
                sock.close()
            finally:
                self.sock = None
            raise


def _read_limited(resp, headers: dict, limit: int) -> bytes:
    declared = headers.get("content-length", "")
    if declared:
        try:
            if int(declared) > limit:
                raise HomepageError("主页响应过大")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HomepageError("主页响应过大")
        chunks.append(chunk)
    return b"".join(chunks)


def _decompress_limited(data: bytes, wbits: int, max_out: int) -> bytes:
    try:
        obj = zlib.decompressobj(wbits)
        out = obj.decompress(data, max_out + 1)
        if len(out) > max_out or obj.unconsumed_tail:
            raise HomepageError("主页压缩响应过大")
        tail = obj.flush(max_out + 1 - len(out))
        out += tail
    except HomepageError:
        raise
    except Exception:
        raise HomepageError("主页压缩响应无效") from None
    if len(out) > max_out:
        raise HomepageError("主页压缩响应过大")
    return out


def _decode_body(resp, headers: dict) -> str:
    raw = _read_limited(resp, headers, MAX_COMPRESSED_BYTES)
    encoding = (headers.get("content-encoding") or "").strip().lower()
    if encoding in ("", "identity"):
        body = raw
    elif encoding in ("gzip", "x-gzip"):
        body = _decompress_limited(raw, 16 + zlib.MAX_WBITS, MAX_DECOMPRESSED_BYTES)
    elif encoding == "deflate":
        try:
            body = _decompress_limited(raw, zlib.MAX_WBITS, MAX_DECOMPRESSED_BYTES)
        except HomepageError:
            body = _decompress_limited(raw, -zlib.MAX_WBITS, MAX_DECOMPRESSED_BYTES)
    else:
        raise HomepageError("主页使用了不支持的压缩格式")
    if encoding not in ("", "identity"):
        if len(body) > 512 * 1024 and len(raw) > 0 and len(body) > max(64 * 1024, len(raw) * 100):
            raise HomepageError("主页压缩比异常")
        if len(body) > MAX_DECOMPRESSED_BYTES:
            raise HomepageError("主页压缩响应过大")
    content_type = headers.get("content-type", "")
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime not in _TEXT_TYPES:
        raise HomepageError("主页不是文本网页类型")
    match = re.search(r"charset\s*=\s*[\"']?([\w.-]+)", content_type, re.I)
    charsets = []
    if match:
        charsets.append(match.group(1))
    charsets.extend(["utf-8", "gb18030", "latin-1"])
    for charset in charsets:
        try:
            return body.decode(charset)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


def _request_once(url: str, ip: str, timeout: float):
    parts = urlsplit(url)
    host = parts.hostname or ""
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    conn = None
    resp = None
    try:
        conn = _PinnedHTTPSConnection(
            host, ip, port=443, timeout=timeout, context=context
        )
        conn.request(
            "GET",
            target,
            headers={
                "User-Agent": "PaperNexusAuthorProfile/1.0",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        status = int(getattr(resp, "status", 0) or 0)
        headers = {}
        for key, value in resp.getheaders() or []:
            headers[str(key).lower()] = str(value)
        if status in _REDIRECT_STATUSES:
            location = headers.get("location", "").strip()
            if not location:
                raise HomepageError("主页重定向缺少目标地址")
            return {"redirect": location}
        if status != 200:
            raise HomepageError(f"主页返回 HTTP {status}")
        text = _decode_body(resp, headers)
        # Rich-text faculty sites can spend most of the byte budget on
        # formatting. Cap HTML after extracting its text, not mid-table.
        truncated = len(text) > MAX_TEXT_CHARS and headers.get("content-type", "").lower().startswith("text/plain")
        if truncated:
            text = text[:MAX_TEXT_CHARS]
        return {"text": text, "truncated": truncated}
    except HomepageError:
        raise
    except ssl.SSLCertVerificationError:
        raise HomepageError("主页 HTTPS 证书校验失败") from None
    except (OSError, http.client.RemoteDisconnected):
        if resp is None:
            raise _ConnectionFailure("主页连接失败或超时") from None
        raise HomepageError("主页响应中断或超时") from None
    except Exception:
        raise HomepageError("主页连接失败或超时") from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def fetch_homepage(url: str, *, max_redirects: int = MAX_REDIRECTS) -> dict:
    """Fetch one public homepage.  Raises HomepageError with safe messages."""
    deadline = time.monotonic() + TIMEOUT_TOTAL
    current = validate_url(url)
    redirects = 0
    while True:
        host = urlsplit(current).hostname or ""
        for ip, step in _public_endpoints(host, deadline):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HomepageError("主页获取超时")
            try:
                result = _request_once(current, ip, min(step, remaining))
                break
            except _ConnectionFailure:
                continue
        else:
            raise HomepageError("主页的可用公网地址均连接失败或超时")
        if "redirect" in result:
            redirects += 1
            if redirects > max_redirects:
                raise HomepageError("主页重定向次数过多")
            target = urljoin(current, result["redirect"])
            current = validate_url(target)
            continue
        warnings = []
        if result.get("truncated"):
            warnings.append("主页文本过长，已截取前 100000 字符")
        return {
            "text": result["text"],
            "url": current,
            "warnings": warnings,
        }
