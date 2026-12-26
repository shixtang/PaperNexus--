import unittest
from unittest.mock import patch, MagicMock
from urllib.parse import urlsplit

from core import abstract_web as web


PAPER = {"doi": "10.1000/test", "title": "A comparative study of porous solids"}
ABSTRACT = "This study compares several porous solids under the same conditions to test material performance."


class WebTests(unittest.TestCase):
    def _pool(self, status=200, headers=None, body=b""):
        pool = MagicMock()
        response = (
            pool.__enter__.return_value.urlopen.return_value.__enter__.return_value
        )
        response.status = status
        response.headers = headers or {}
        response.stream.return_value = [body] if body else []
        return pool

    def test_html_only_matching(self):
        page = (
            '<meta name="citation_doi" content="10.1000/test">'
            '<section class="abstract"><p>' + ABSTRACT + "</p></section>"
        ).encode()
        with patch.object(web, "_download", return_value=page):
            self.assertEqual(web.lookup(PAPER)["abstract"], ABSTRACT)
            self.assertFalse(web.lookup(dict(PAPER, doi="10.1000/other"))["abstract"])

    def test_no_teaser(self):
        page = f'<meta name="citation_doi" content="10.1000/test"><meta name="description" content="{ABSTRACT}">'
        self.assertFalse(web._html(page.encode(), PAPER["doi"], PAPER["title"]))

    def test_pdf(self):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_textbox(
                fitz.Rect(20, 20, 550, 720),
                PAPER["title"]
                + "\nAbstract\n"
                + ABSTRACT
                + "\n1 Introduction\nNot abstract.",
            )
            data = doc.tobytes()
        with patch.object(
            web, "_download", side_effect=[web.Unavailable("HTTP 403"), data]
        ):
            result = web.lookup(PAPER, "https://journal.example/test.pdf")
            self.assertEqual(result["abstract"], ABSTRACT)
            self.assertIn("403", result["errors"][0])
        self.assertFalse(
            web._pdf(data, "10.1000/other", "unrelated title from journal")
        )

    def test_redirect(self):
        pool = MagicMock()
        response = (
            pool.__enter__.return_value.urlopen.return_value.__enter__.return_value
        )
        response.status = 302
        response.headers = {"Location": "https://internal.example/"}
        with (
            patch.object(
                web.socket,
                "getaddrinfo",
                side_effect=[
                    [(None, None, None, None, ("8.8.8.8", 443))],
                    [(None, None, None, None, ("127.0.0.1", 443))],
                ],
            ),
            patch.object(
                web.urllib3, "HTTPSConnectionPool", return_value=pool
            ) as client,
            patch.object(web, "get_domain_limiter"),
        ):
            result = web.lookup(PAPER)
            self.assertFalse(result["abstract"])
            self.assertIn("非公网", result["errors"][0])
            client.assert_called_once()

    def test_fake_ip_trusted_publisher_host(self):
        page = (
            '<meta name="citation_doi" content="10.1000/test">'
            '<section class="abstract"><p>' + ABSTRACT + "</p></section>"
        ).encode()
        pool = self._pool(body=page)
        with (
            patch.object(
                web.socket,
                "getaddrinfo",
                return_value=[(None, None, None, None, ("198.18.0.10", 443))],
            ) as dns,
            patch.object(
                web.urllib3, "HTTPSConnectionPool", return_value=pool
            ) as client,
            patch.object(web, "get_domain_limiter") as limiter,
        ):
            result = web.lookup(PAPER)
        self.assertEqual(result["abstract"], ABSTRACT)
        dns.assert_called_once_with("doi.org", 443, type=web.socket.SOCK_STREAM)
        self.assertEqual(client.call_args.args[0], "198.18.0.10")
        self.assertEqual(client.call_args.kwargs["server_hostname"], "doi.org")
        self.assertEqual(client.call_args.kwargs["assert_hostname"], "doi.org")
        self.assertEqual(client.call_args.kwargs["cert_reqs"], "CERT_REQUIRED")
        limiter.return_value.acquire.assert_called_once()

    def test_fake_ipv4_with_public_ipv6(self):
        answers = [(None, None, None, None, (ip, 443))
                   for ip in ("198.18.0.153", "2606:4700:20::ac43:4503")]
        with patch.object(web.socket, "getaddrinfo", return_value=answers), \
             patch.object(web.urllib3, "HTTPSConnectionPool", return_value=self._pool(body=b"ok")) as pool, \
             patch.object(web, "get_domain_limiter"):
            web.lookup(PAPER)
        self.assertEqual(pool.call_args.args[0], "198.18.0.153")

    def test_fake_ip_untrusted_redirect_rejected(self):
        pool = self._pool(
            status=302, headers={"Location": "https://evil.example/"}
        )
        with (
            patch.object(
                web.socket,
                "getaddrinfo",
                side_effect=[
                    [(None, None, None, None, ("198.18.0.10", 443))],
                    [(None, None, None, None, ("198.18.0.11", 443))],
                ],
            ),
            patch.object(
                web.urllib3, "HTTPSConnectionPool", return_value=pool
            ) as client,
            patch.object(web, "get_domain_limiter"),
        ):
            result = web.lookup(PAPER)
        self.assertFalse(result["abstract"])
        self.assertIn("非公网", result["errors"][0])
        client.assert_called_once()

    def test_mixed_fake_and_private_rejected(self):
        with (
            patch.object(
                web.socket,
                "getaddrinfo",
                return_value=[
                    (None, None, None, None, ("198.18.0.10", 443)),
                    (None, None, None, None, ("127.0.0.1", 443)),
                ],
            ),
            patch.object(web.urllib3, "HTTPSConnectionPool") as client,
            patch.object(web, "get_domain_limiter"),
        ):
            result = web.lookup(PAPER)
        self.assertFalse(result["abstract"])
        self.assertIn("非公网", result["errors"][0])
        client.assert_not_called()

    def test_literal_ip_and_oa_pdf_fake_ip_rejected(self):
        with (
            patch.object(web.socket, "getaddrinfo") as dns,
            patch.object(web.urllib3, "HTTPSConnectionPool") as client,
        ):
            with self.assertRaisesRegex(web.Unavailable, "链接不受支持"):
                web._download(
                    "https://198.18.0.10/test",
                    1024,
                    trusted_hosts=web._TRUSTED_PUBLISHER_HOSTS,
                )
            dns.assert_not_called()
        with (
            patch.object(
                web.socket,
                "getaddrinfo",
                return_value=[(None, None, None, None, ("198.18.0.10", 443))],
            ),
            patch.object(web.urllib3, "HTTPSConnectionPool") as client,
        ):
            with self.assertRaisesRegex(web.Unavailable, "非公网"):
                web._download("https://journal.example/test.pdf", 1024)
            client.assert_not_called()

    def test_elsevier_canonical_page_and_noise(self):
        page = (
            '<meta name="citation_doi" content="10.1000/test">'
            '<div class="highlights"><p>Highlights must not be used as the abstract '
            "even though they are long enough to look like one.</p></div>"
            '<section class="graphical-abstract"><p>Graphical abstract must not be '
            "used either because it is not the article abstract.</p></section>"
            '<div class="abstract author"><h2>Abstract</h2><p>'
            + ABSTRACT
            + "</p></div>"
        ).encode()
        pools = [
            self._pool(
                status=302,
                headers={
                    "Location": (
                        "https://linkinghub.elsevier.com/retrieve/pii/"
                        "S0957416600001234"
                    )
                },
            ),
            self._pool(body=page),
        ]

        def dns(host, *args, **kwargs):
            if host in ("doi.org", "www.sciencedirect.com"):
                return [(None, None, None, None, ("198.18.0.10", 443))]
            raise AssertionError(host)

        with (
            patch.object(web.socket, "getaddrinfo", side_effect=dns),
            patch.object(
                web.urllib3, "HTTPSConnectionPool", side_effect=pools
            ) as client,
            patch.object(web, "get_domain_limiter"),
        ):
            result = web.lookup(PAPER)
        self.assertEqual(result["abstract"], ABSTRACT)
        self.assertEqual(client.call_count, 2)
        self.assertEqual(
            client.call_args_list[1].kwargs["server_hostname"],
            "www.sciencedirect.com",
        )
        self.assertEqual(
            pools[1].__enter__.return_value.urlopen.call_args.args[1],
            "/science/article/abs/pii/S0957416600001234",
        )

    def test_elsevier_pii_validation_and_embedded_noise(self):
        self.assertEqual(
            web._elsevier_canonical(
                urlsplit(
                    "https://linkinghub.elsevier.com/retrieve/pii/"
                    "S0957-4166(00)00123-4"
                ),
                "linkinghub.elsevier.com",
            ),
            "https://www.sciencedirect.com/science/article/abs/pii/"
            "S0957-4166(00)00123-4",
        )
        self.assertIsNone(
            web._elsevier_canonical(
                urlsplit(
                    "https://linkinghub.elsevier.com/retrieve/pii/"
                    "not-a-valid-pii/extra"
                ),
                "linkinghub.elsevier.com",
            )
        )
        page = (
            '<meta name="citation_doi" content="10.1000/test">'
            '<section class="abstract">'
            '<div class="highlights"><p>Highlight text inside the abstract container '
            "must be ignored because it is not the article abstract.</p></div>"
            '<figure><figcaption><p>Graphical caption text inside the abstract '
            "container must also be ignored by the parser.</p></figcaption></figure>"
            "<p>" + ABSTRACT + "</p></section>"
        )
        self.assertEqual(web._html(page.encode(), PAPER["doi"], PAPER["title"]), ABSTRACT)
