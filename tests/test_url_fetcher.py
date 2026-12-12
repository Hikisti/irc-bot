import queue
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock, patch

import pytest
import requests

import url_fetcher
from url_fetcher import URLFetcher

REAL_RESOLVE = URLFetcher._resolve  # the autouse public_dns fixture replaces it for every test


def make_response(text="", status_code=200, apparent_encoding="utf-8"):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.apparent_encoding = apparent_encoding
    resp.content = text.encode("utf-8")
    resp.headers = {"content-type": "text/html; charset=utf-8"}
    resp.raise_for_status = MagicMock()
    resp.iter_content = lambda chunk_size=1: iter([resp.content])
    resp.close = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(response=resp)
    return resp


@pytest.fixture
def bot():
    return MagicMock()


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """No test resolves a name for real: every host is a public address unless a test says otherwise."""
    monkeypatch.setattr(URLFetcher, "_resolve", lambda self, host: {"93.184.216.34"})


@pytest.fixture
def fetcher(bot):
    return URLFetcher(bot)


class TestExtractUrls:
    def test_finds_single_url(self, fetcher):
        assert fetcher.extract_urls("check this out https://example.com/page") == [
            "https://example.com/page"
        ]

    def test_finds_multiple_urls(self, fetcher):
        text = "https://a.com and http://b.com/x"
        assert fetcher.extract_urls(text) == ["https://a.com", "http://b.com/x"]

    def test_no_url_returns_empty_list(self, fetcher):
        assert fetcher.extract_urls("no links here") == []

    def test_stops_at_whitespace_and_quotes(self, fetcher):
        text = 'link "https://example.com/page" end'
        assert fetcher.extract_urls(text) == ["https://example.com/page"]


class TestIsBlacklisted:
    @pytest.mark.parametrize("domain", ["x.com", "nettiauto.com"])
    def test_exact_blacklisted_domain(self, fetcher, domain):
        assert fetcher.is_blacklisted(domain) is True

    def test_subdomain_of_blacklisted_domain(self, fetcher):
        assert fetcher.is_blacklisted("old.reddit.com") is True

    def test_case_insensitive(self, fetcher):
        assert fetcher.is_blacklisted("X.COM") is True

    def test_non_blacklisted_domain(self, fetcher):
        assert fetcher.is_blacklisted("example.com") is False

    def test_similar_but_not_matching_domain_is_not_blacklisted(self, fetcher):
        # "notnettiauto.com" must not be treated as a subdomain of nettiauto.com
        assert fetcher.is_blacklisted("notnettiauto.com") is False


class TestGetTitle:
    def test_blacklisted_domain_returns_none_without_request(self, fetcher):
        with patch.object(fetcher.session, "get") as mock_get:
            result = fetcher.get_title("https://x.com/some/post")
        mock_get.assert_not_called()
        assert result is None

    def test_generic_page_uses_og_title(self, fetcher):
        html = '<html><head><meta property="og:title" content="OG Title"><title>Fallback</title></head></html>'
        with patch.object(fetcher.session, "get", return_value=make_response(html)):
            result = fetcher.get_title("https://example.com/page")
        assert result == "OG Title"

    @pytest.mark.parametrize("url", [
        "https://fi.wikipedia.org/wiki/Suomi",
        "https://en.wikipedia.org/wiki/Finland?wprov=sfla1",
        "https://commons.wikimedia.org/wiki/File:X.jpg",
        "https://www.wikidata.org/wiki/Q33",
    ])
    def test_wikimedia_links_send_a_descriptive_user_agent(self, fetcher, url):
        html = "<html><head><title>Suomi</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)) as mock_get:
            assert fetcher.get_generic_title(url) == "Suomi"
        agent = mock_get.call_args.kwargs["headers"]["User-Agent"]
        assert agent == URLFetcher.WIKIMEDIA_USER_AGENT
        assert "KukistiBot" in agent and "github.com" in agent

    @pytest.mark.parametrize("url", [
        "https://example.com/wiki/Suomi",
        "https://notwikipedia.org/wiki/Suomi",
        "https://wikipedia.org.example.com/wiki/Suomi",
    ])
    def test_other_links_keep_the_browser_user_agent(self, fetcher, url):
        html = "<html><head><title>Suomi</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)) as mock_get:
            fetcher.get_generic_title(url)
        assert mock_get.call_args.kwargs["headers"] is None
        assert fetcher.session.headers["User-Agent"].startswith("Mozilla/5.0")

    def test_generic_page_falls_back_to_title_tag(self, fetcher):
        html = "<html><head><title>Plain Title</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)):
            result = fetcher.get_title("https://example.com/page")
        assert result == "Plain Title"

    def test_generic_page_without_title_returns_none(self, fetcher):
        html = "<html><head></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)):
            result = fetcher.get_title("https://example.com/page")
        assert result is None

    def test_a_failed_lookup_sends_nothing_to_the_channel(self, fetcher):
        with patch.object(fetcher.session, "get", side_effect=requests.exceptions.ConnectionError):
            fetcher.detect_and_fetch("nick", "#chan", "see https://example.com/page")
        fetcher.bot.send_message.assert_not_called()

    def test_a_timeout_posts_nothing_and_is_journaled(self, fetcher, capsys):
        with patch.object(fetcher.session, "get", side_effect=requests.exceptions.Timeout):
            result = fetcher.get_title("https://example.com/page")
        assert result is None
        assert "URL title: none for example.com: the webpage request timed out." in capsys.readouterr().out

    def test_a_connection_error_posts_nothing_and_is_journaled(self, fetcher, capsys):
        with patch.object(
            fetcher.session, "get", side_effect=requests.exceptions.ConnectionError
        ):
            result = fetcher.get_title("https://example.com/page")
        assert result is None
        assert "URL title: none for example.com: Could not connect to the webpage." in capsys.readouterr().out

    def test_youtube_url_uses_oembed(self, fetcher):
        oembed_data = {"title": "Cool Video", "author_name": "Some Channel"}
        with patch.object(fetcher.session, "get", return_value=make_response()) as mock_get:
            mock_get.return_value.json.return_value = oembed_data
            result = fetcher.get_title("https://www.youtube.com/watch?v=abc123")
        assert result == "YouTube: Cool Video (by Some Channel)"

    def test_youtube_shorts_url_extracts_video_id(self, fetcher):
        with patch.object(fetcher.session, "get") as mock_get:
            mock_get.return_value = make_response()
            mock_get.return_value.json.return_value = {"title": "T", "author_name": "A"}
            fetcher.get_title("https://www.youtube.com/shorts/xyz789")
        called_url = mock_get.call_args[0][0]
        assert parse_qs(urlparse(called_url).query)["url"] == ["https://www.youtube.com/watch?v=xyz789"]

    def test_a_youtube_id_cannot_add_parameters_to_the_oembed_request(self, fetcher):
        with patch.object(fetcher.session, "get") as mock_get:
            mock_get.return_value = make_response()
            mock_get.return_value.json.return_value = {"title": "T", "author_name": "A"}
            fetcher.get_title("https://youtu.be/abc&format=xml&url=https://evil.example/")
        query = parse_qs(urlparse(mock_get.call_args[0][0]).query)
        assert query == {"url": ["https://www.youtube.com/watch?v=abc&format=xml&url=https://evil.example/"],
                         "format": ["json"]}
        assert mock_get.call_args.kwargs["allow_redirects"] is False

    def test_youtube_invalid_url_posts_nothing_and_is_journaled(self, fetcher, capsys):
        assert fetcher.get_title("https://www.youtube.com/watch") is None
        assert "URL title: none for www.youtube.com: Invalid YouTube URL." in capsys.readouterr().out

    def test_youtu_be_short_link_uses_oembed(self, fetcher):
        with patch.object(fetcher.session, "get") as mock_get:
            mock_get.return_value = make_response()
            mock_get.return_value.json.return_value = {"title": "T", "author_name": "A"}
            result = fetcher.get_title("https://youtu.be/xyz789")
        called_url = mock_get.call_args[0][0]
        assert parse_qs(urlparse(called_url).query)["url"] == ["https://www.youtube.com/watch?v=xyz789"]
        assert result == "YouTube: T (by A)"

    def test_domain_containing_youtube_as_a_substring_is_not_treated_as_youtube(self, fetcher):
        # Regression test: "youtube.com" in domain (a plain substring
        # check) would also match "notyoutube.com" - must require an
        # exact match or a real subdomain, like is_blacklisted() already
        # does for its own domain list.
        html = "<html><head><title>Not YouTube At All</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)) as mock_get:
            result = fetcher.get_title("https://notyoutube.com/watch?v=abc123")
        assert result == "Not YouTube At All"
        assert "oembed" not in mock_get.call_args[0][0]

    def test_a_youtube_oembed_failure_posts_nothing_and_is_journaled(self, fetcher, capsys):
        with patch.object(fetcher.session, "get", side_effect=requests.exceptions.Timeout):
            result = fetcher.get_title("https://www.youtube.com/watch?v=abc123")
        assert result is None
        assert "URL title: none for www.youtube.com: YouTube request timed out." in capsys.readouterr().out

    def test_youtube_oembed_invalid_json_is_not_a_contact_failure(self, fetcher, capsys):
        # Regression test: requests.exceptions.JSONDecodeError (raised by
        # response.json() on a non-JSON body) is also a RequestException,
        # so without format_request_error's dedicated branch this used to
        # be misreported as "Failed to contact YouTube" even though the
        # server did respond.
        resp = make_response()
        resp.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "not json", 0)
        with patch.object(fetcher.session, "get", return_value=resp):
            result = fetcher.get_title("https://www.youtube.com/watch?v=abc123")
        assert result is None
        assert "Invalid response from YouTube." in capsys.readouterr().out  # not "Failed to contact"

    def test_unexpected_exception_in_dispatch_posts_nothing_and_is_journaled(self, fetcher, capsys):
        # get_title()'s own catch-all, distinct from get_generic_title's/
        # get_youtube_info's own (format_request_error-based) handling -
        # this one guards the dispatch/blacklist logic itself.
        with patch.object(fetcher, "get_generic_title", side_effect=RuntimeError("boom")):
            result = fetcher.get_title("https://example.com/page")
        assert result is None
        assert "URL title: none for example.com: RuntimeError: boom" in capsys.readouterr().out


def real_response(body: bytes, content_type=None):
    """A real requests.Response, so the charset handling under test is
    requests' own and not a mock's."""
    resp = requests.Response()
    resp.status_code = 200
    resp._content = body
    resp._content_consumed = True  # as after a real read; close() then has no connection to release
    if content_type:
        resp.headers["content-type"] = content_type
    return resp


def resolving_to(mapping):
    """A _resolve() replacement: host -> the addresses it resolves to."""
    def resolve(self, host):
        return set(mapping[host]) if host in mapping else {"93.184.216.34"}
    return resolve


def redirect(location, status=302):
    resp = make_response("", status_code=status)
    resp.headers = {"location": location}
    resp.raise_for_status = MagicMock()  # a redirect is not an error
    return resp


class TestOnlyPublicAddressesAreFetched:
    """A link anyone can post must not make the bot read services on its own machine or network."""

    @pytest.mark.parametrize("address, public", [
        ("64:ff9b::7f00:1", False), ("64:ff9b::a00:1", False), ("::7f00:1", False), ("::a9fe:a9fe", False),
        ("64:ff9b::808:808", True), ("::808:808", True), ("2606:4700::1111", True), ("::1", False), ("::", False),
    ])
    def test_an_ipv4_address_inside_ipv6_is_judged_as_that_ipv4_address(self, address, public):
        assert url_fetcher._is_public_address(address) is public

    @pytest.mark.parametrize("url", [
        "http://127.0.0.1/", "http://127.0.0.1:8080/admin", "http://localhost/", "http://0.0.0.0/",
        "http://10.1.2.3/", "http://192.168.0.10/", "http://172.16.5.5/", "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/", "http://[::1]/", "http://[fe80::1]/", "http://[fc00::1]/", "http://[::ffff:127.0.0.1]/",
        "http://[64:ff9b::7f00:1]/", "http://[64:ff9b::a9fe:a9fe]/", "http://[::7f00:1]/",
    ])
    def test_non_public_addresses_are_never_requested(self, fetcher, url):
        # No fixture override here: _resolve() is the real one, a literal address resolves to itself;
        # "localhost" is the one name resolved for real, and always to a loopback address.
        with patch.object(URLFetcher, "_resolve", REAL_RESOLVE), \
                patch.object(fetcher.session, "get") as mock_get:
            assert fetcher.get_title(url) is None  # nothing is said in the channel
        mock_get.assert_not_called()

    def test_a_name_that_resolves_to_a_private_address_is_refused(self, fetcher, monkeypatch):
        monkeypatch.setattr(URLFetcher, "_resolve", resolving_to({"intranet.example": ["10.0.0.7"]}))
        with patch.object(fetcher.session, "get") as mock_get:
            assert fetcher.get_title("https://intranet.example/page") is None
        mock_get.assert_not_called()

    def test_one_private_address_among_public_ones_is_enough_to_refuse(self, fetcher, monkeypatch):
        monkeypatch.setattr(URLFetcher, "_resolve", resolving_to({"mixed.example": ["93.184.216.34", "127.0.0.1"]}))
        with patch.object(fetcher.session, "get") as mock_get:
            assert fetcher.get_title("https://mixed.example/") is None
        mock_get.assert_not_called()

    @pytest.mark.parametrize("url", [
        "http://127.0.0.1:8080\\@example.com/", "http://169.254.169.254\\@example.com/latest/meta-data/",
        "http://[::1]\\@example.com/",
    ])
    def test_the_host_checked_is_the_host_connected_to(self, fetcher, url):
        # urlparse reads these as example.com, urllib3 (what requests connects with) as the internal address.
        with patch.object(URLFetcher, "_resolve", REAL_RESOLVE), \
                patch.object(fetcher.session, "get") as mock_get:
            assert fetcher.get_title(url) is None
        mock_get.assert_not_called()

    @pytest.mark.parametrize("url", ["http://example.com:99999/", "http://example.com:x/"])
    def test_an_address_the_http_library_cannot_read_is_refused(self, fetcher, url, capsys):
        with patch.object(fetcher.session, "get") as mock_get:
            assert fetcher.get_title(url) is None
        mock_get.assert_not_called()
        assert "(not an http(s) address)" in capsys.readouterr().out

    def test_a_non_ascii_host_is_still_fetched(self, fetcher, monkeypatch):
        checked = []
        monkeypatch.setattr(URLFetcher, "_resolve", lambda self, host: checked.append(host) or {"93.184.216.34"})
        html = "<html><head><title>Hei</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)):
            assert fetcher.get_title("https://ääkkönen.fi/sivu") == "Hei"
        assert checked == ["xn--kknen-fraa0m.fi"]  # the name as it is looked up when connecting

    def test_a_refusal_is_journaled_without_the_path(self, fetcher, capsys):
        with patch.object(URLFetcher, "_resolve", REAL_RESOLVE):
            fetcher.get_title("http://127.0.0.1/secret?token=abc")
        out = capsys.readouterr().out
        assert "127.0.0.1" in out and "token" not in out

    def test_a_public_address_is_fetched_as_before(self, fetcher):
        html = "<html><head><title>Hello</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)) as mock_get:
            assert fetcher.get_title("https://example.com/") == "Hello"
        assert mock_get.call_args.kwargs["allow_redirects"] is False

    def test_a_name_that_does_not_resolve_posts_nothing(self, fetcher, monkeypatch, capsys):
        def no_such_host(self, host):
            raise OSError("Name or service not known")
        monkeypatch.setattr(URLFetcher, "_resolve", no_such_host)
        with patch.object(fetcher.session, "get", side_effect=requests.exceptions.ConnectionError):
            assert fetcher.get_title("https://no-such-host.example/") is None
        assert "URL title: none for no-such-host.example: Could not connect to the webpage." in capsys.readouterr().out


class LoopbackServer:
    """A TCP server on 127.0.0.1 that records every byte a client sends and answers nothing (local only)."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.settimeout(5)
        self.port = self.listener.getsockname()[1]
        self.received, self.connections = b"", 0
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        self.connections += 1
        conn.settimeout(2)
        try:
            while data := conn.recv(4096):
                self.received += data
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.listener.close()
        self.thread.join(timeout=5)


class TestThePeerIsChecked:
    """The check before the request resolves the name, and requests resolves it again to connect; a name whose
    answer changes in between could pass the first and reach an internal address (#82). The connection's own
    peer is checked before anything is sent. The autouse public_dns fixture plays the first, lying answer."""

    @pytest.fixture
    def server(self):
        server = LoopbackServer()
        yield server
        server.close()

    @pytest.mark.parametrize("scheme", ["http", "https"])
    def test_a_connection_that_lands_on_an_internal_address_sends_nothing(self, fetcher, server, capsys, scheme):
        assert fetcher.get_title(f"{scheme}://127.0.0.1:{server.port}/admin") is None
        server.thread.join(timeout=5)  # ends once the refused client has closed the socket
        assert server.connections == 1 and server.received == b""  # connected, then refused before a byte
        assert "(connected to a non-public address)" in capsys.readouterr().out

    def test_a_public_peer_is_let_through(self):
        class Base:
            def _new_conn(self):
                return sock
        class Checked(url_fetcher._PublicPeerMixin, Base):
            host = "example.com"
        sock = MagicMock()
        sock.getpeername.return_value = ("93.184.216.34", 443)
        assert Checked()._new_conn() is sock
        sock.getpeername.return_value = ("::ffff:10.0.0.1", 443, 0, 0)
        with pytest.raises(url_fetcher._RefusedURL):
            Checked()._new_conn()
        sock.close.assert_called_once()

    def test_a_socket_that_cannot_be_registered_is_closed(self, monkeypatch):
        class Base:
            def _new_conn(self):
                return sock
        class Checked(url_fetcher._PublicPeerMixin, Base):
            host = "example.com"
        sock = MagicMock()
        sock.getpeername.return_value = ("93.184.216.34", 443)
        sock.dup.side_effect = OSError("too many open files")
        monkeypatch.setattr(url_fetcher._this_fetch, "connections", url_fetcher._FetchConnections(), raising=False)
        with pytest.raises(OSError):
            Checked()._new_conn()
        sock.close.assert_called_once()

    def test_no_proxy_or_netrc_from_the_environment(self, fetcher):
        assert fetcher.session.trust_env is False
        assert all(isinstance(fetcher.session.get_adapter(f"{s}://example.com/"), url_fetcher._PublicPeerAdapter)
                   for s in ("http", "https"))


class TestRedirects:
    def test_a_redirect_to_a_public_page_is_followed(self, fetcher):
        html = "<html><head><title>Final</title></head></html>"
        responses = [redirect("https://example.org/next"), make_response(html)]
        with patch.object(fetcher.session, "get", side_effect=responses) as mock_get:
            assert fetcher.get_title("https://example.com/") == "Final"
        assert [c.args[0] for c in mock_get.call_args_list] == ["https://example.com/", "https://example.org/next"]

    def test_a_relative_redirect_is_resolved_against_the_current_address(self, fetcher):
        html = "<html><head><title>Final</title></head></html>"
        responses = [redirect("/moved", 301), make_response(html)]
        with patch.object(fetcher.session, "get", side_effect=responses) as mock_get:
            fetcher.get_title("https://example.com/old")
        assert mock_get.call_args_list[1].args[0] == "https://example.com/moved"

    def test_a_redirect_to_an_internal_address_is_refused_at_that_hop(self, fetcher, monkeypatch):
        monkeypatch.setattr(URLFetcher, "_resolve", resolving_to({"metadata.internal": ["169.254.169.254"]}))
        with patch.object(fetcher.session, "get", side_effect=[redirect("http://metadata.internal/latest")]) as mock_get:
            assert fetcher.get_title("https://example.com/short") is None
        assert mock_get.call_count == 1  # the first, public hop only

    def test_a_backslash_redirect_to_an_internal_address_is_refused_at_that_hop(self, fetcher, monkeypatch):
        monkeypatch.setattr(URLFetcher, "_resolve", resolving_to({"example.com": ["93.184.216.34"], "169.254.169.254": ["169.254.169.254"]}))
        hop = redirect("http://169.254.169.254\\@example.com/latest")
        with patch.object(fetcher.session, "get", side_effect=[hop]) as mock_get:
            assert fetcher.get_title("https://example.com/short") is None
        assert mock_get.call_count == 1  # the first, public hop only

    @pytest.mark.parametrize("location", ["file:///etc/passwd", "ftp://example.com/x", "gopher://example.com/"])
    def test_a_redirect_to_a_non_http_scheme_is_refused(self, fetcher, location):
        with patch.object(fetcher.session, "get", side_effect=[redirect(location)]) as mock_get:
            assert fetcher.get_title("https://example.com/") is None
        assert mock_get.call_count == 1

    def test_a_redirect_loop_posts_nothing(self, fetcher, capsys):
        with patch.object(fetcher.session, "get", side_effect=lambda *a, **k: redirect("https://example.com/again")) as mock_get:
            result = fetcher.get_title("https://example.com/")
        assert result is None
        assert "URL title: none for example.com: Failed to contact the webpage." in capsys.readouterr().out
        assert mock_get.call_count == URLFetcher.MAX_REDIRECTS + 1

    def test_the_headers_stay_with_every_hop(self, fetcher):
        html = "<html><head><title>Final</title></head></html>"
        with patch.object(fetcher.session, "get", side_effect=[redirect("https://en.wikipedia.org/x"), make_response(html)]) as mock_get:
            fetcher.get_title("https://fi.wikipedia.org/x")
        assert all(c.kwargs["headers"]["User-Agent"] == URLFetcher.WIKIMEDIA_USER_AGENT for c in mock_get.call_args_list)


class FakeStream:
    """The raw body of a response: `chunks` first, then (optionally) endless filler; counts what was read."""
    def __init__(self, chunks, endless=False):
        self.chunks, self.endless, self.read_bytes, self.closed = list(chunks), endless, 0, False

    def read(self, amt=None, *args, **kwargs):
        if self.chunks:
            data = self.chunks.pop(0)
        elif self.endless:
            data = b"x" * (amt or 16384)
        else:
            data = b""
        self.read_bytes += len(data)
        return data

    def close(self):
        self.closed = True


def streamed_response(raw):
    """A real, unread requests.Response over `raw`, as session.get(stream=True) returns it."""
    resp = requests.Response()
    resp.status_code = 200
    resp.raw = raw
    resp.headers["content-type"] = "text/html; charset=utf-8"
    return resp


class TestBoundedRead:
    def test_a_response_that_never_ends_is_read_only_up_to_the_cap(self, fetcher):
        raw = FakeStream([b"<html><head><title>Early title</title></head><body>"], endless=True)
        with patch.object(fetcher.session, "get", return_value=streamed_response(raw)):
            assert fetcher.get_title("https://example.com/big") == "Early title"
        assert raw.read_bytes <= URLFetcher.MAX_PAGE_BYTES + 16384  # it stopped at the cap, not at the end
        assert raw.closed

    def test_the_body_handed_on_is_never_longer_than_the_cap(self, fetcher):
        raw = FakeStream([b"<html><head><title>T</title></head><body>"], endless=True)
        with patch.object(fetcher.session, "get", return_value=streamed_response(raw)):
            response = fetcher._fetch_page("https://example.com/", None)
        assert len(response.content) == URLFetcher.MAX_PAGE_BYTES

    def test_a_slow_drip_is_cut_off_at_the_time_limit(self, fetcher):
        clock = iter([0, 1, 2, 11, 12, 13, 14])  # monotonic(): start, then past MAX_FETCH_SECONDS on the 3rd chunk
        raw = FakeStream([b"<html><head><title>Slow</title>", b"a", b"b", b"c", b"d", b"e"])
        with patch.object(fetcher.session, "get", return_value=streamed_response(raw)), \
                patch("url_fetcher.time.monotonic", side_effect=lambda: next(clock)):
            response = fetcher._fetch_page("https://example.com/", None)
        assert response.content == b"<html><head><title>Slow</title>ab"  # what arrived before the limit

    def test_an_error_status_closes_the_stream_and_journals_it(self, fetcher, capsys):
        raw = FakeStream([b"<html>nope</html>"])
        resp = streamed_response(raw)
        resp.status_code = 403
        resp.reason = "Forbidden"
        with patch.object(fetcher.session, "get", return_value=resp):
            assert fetcher.get_title("https://example.com/") is None
        assert "URL title: none for example.com: the webpage returned HTTP 403 Forbidden." in capsys.readouterr().out
        assert raw.closed


class TestPageEncoding:
    """Issue #24: a statistical charset guess must not override a declared one."""

    YLE = "Glen Kamaran lähtö Huuhkajista voi jopa kostautua QPR:lle – Palloliitto aikoo viedä asian Fifalle"
    HTML = '<html><head><meta property="og:title" content="{}"><title>x</title></head></html>'

    def _title(self, fetcher, resp):
        with patch.object(fetcher.session, "get", return_value=resp):
            return fetcher.get_generic_title("https://example.com/a")

    def test_declared_utf8_is_not_overridden_by_a_wrong_guess(self, fetcher):
        """The real case: apparent_encoding said mac_greek for this page."""
        resp = real_response(self.HTML.format(self.YLE).encode("utf-8"), "text/html; charset=utf-8")
        with patch.object(requests.Response, "apparent_encoding", "mac_greek"):
            assert self._title(fetcher, resp) == self.YLE

    def test_charset_with_quotes_and_other_parameters(self, fetcher):
        resp = real_response(self.HTML.format(self.YLE).encode("utf-8"), 'text/html; charset="UTF-8"; x=y')
        assert self._title(fetcher, resp) == self.YLE

    def test_a_declared_legacy_charset_is_honoured(self, fetcher):
        resp = real_response(self.HTML.format("Häkkinen").encode("iso-8859-1"), "text/html; charset=iso-8859-1")
        assert self._title(fetcher, resp) == "Häkkinen"

    @pytest.mark.parametrize("charset", ["iso-8859-1", "ISO-8859-1", "windows-1252", "us-ascii"])
    def test_a_default_single_byte_charset_on_utf8_text_is_read_as_utf8(self, fetcher, charset):
        """Issue #28: a server labelling a UTF-8 page ISO-8859-1 would double every ä/ö."""
        resp = real_response(self.HTML.format(self.YLE).encode("utf-8"), f"text/html; charset={charset}")
        assert self._title(fetcher, resp) == self.YLE

    def test_a_single_byte_charset_on_text_that_is_not_utf8_is_still_honoured(self, fetcher):
        resp = real_response(self.HTML.format("H\u00e4kkinen \u20ac").encode("windows-1252"), "text/html; charset=windows-1252")
        assert self._title(fetcher, resp) == "H\u00e4kkinen \u20ac"

    def test_ascii_text_under_a_single_byte_charset_is_unchanged(self, fetcher):
        resp = real_response(self.HTML.format("Plain title").encode("ascii"), "text/html; charset=iso-8859-1")
        assert self._title(fetcher, resp) == "Plain title"

    def test_a_declared_utf8_charset_is_not_second_guessed(self, fetcher):
        resp = real_response(self.HTML.format(self.YLE).encode("utf-8"), "text/html; charset=utf-8")
        assert self._title(fetcher, resp) == self.YLE

    def test_a_page_of_many_tags_is_read_without_building_them_all(self, fetcher):
        """A tree of every tag is about 200 times the page: 2 MiB of '<b>' was some 400 MiB on a 1 GB server."""
        import tracemalloc
        body = b"<html><head><title>Kept</title></head><body>" + b"<b>" * 200_000
        resp = real_response(body, "text/html; charset=utf-8")
        tracemalloc.start()
        try:
            title = self._title(fetcher, resp)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert title == "Kept"
        assert peak < 20 * 2**20  # the whole tree was about 113 MiB

    @pytest.mark.parametrize("charset, spelled", [("unicode_escape", b"\\ud800"), ("raw_unicode_escape", b"\\ud800"),
                                                  ("utf-7", b"+2AA-")])
    def test_a_title_that_cannot_be_utf8_is_posted_with_a_replacement(self, fetcher, bot, charset, spelled):
        """A charset that spells a lone surrogate (half of a UTF-16 pair) gives a title no UTF-8 line can carry."""
        resp = real_response(b"<html><head><title>A" + spelled + b"B</title></head></html>", f"text/html; charset={charset}")
        with patch.object(fetcher.session, "get", return_value=resp):
            fetcher.detect_and_fetch("nick", "#chan", "https://example.com/a")
        bot.send_message.assert_called_once_with("#chan", "A?B", max_wait=60)

    def test_an_unknown_declared_charset_is_logged(self, fetcher, capsys):
        resp = real_response(self.HTML.format("Plain").encode("utf-8"), "text/html; charset=no-such-charset")
        self._title(fetcher, resp)
        assert "unknown charset 'no-such-charset'" in capsys.readouterr().out

    def test_an_unknown_declared_charset_does_not_break_the_title(self, fetcher):
        resp = real_response(self.HTML.format("Plain").encode("utf-8"), "text/html; charset=no-such-charset")
        assert self._title(fetcher, resp) == "Plain"

    def test_no_declaration_and_valid_utf8_is_read_as_utf8(self, fetcher):
        """requests would default a header without charset to ISO-8859-1."""
        resp = real_response(self.HTML.format(self.YLE).encode("utf-8"), "text/html")
        with patch.object(requests.Response, "apparent_encoding", "mac_greek"):
            assert self._title(fetcher, resp) == self.YLE

    def test_no_content_type_at_all_is_read_as_utf8(self, fetcher):
        resp = real_response(self.HTML.format(self.YLE).encode("utf-8"))
        assert self._title(fetcher, resp) == self.YLE

    def test_no_declaration_and_not_utf8_uses_the_guess(self, fetcher):
        resp = real_response(self.HTML.format("Häkkinen").encode("iso-8859-1"), "text/html")
        with patch.object(requests.Response, "apparent_encoding", "iso-8859-1"):
            assert self._title(fetcher, resp) == "Häkkinen"


class TestDetectAndFetch:
    def test_sends_title_for_each_url(self, fetcher, bot):
        html = "<html><head><title>Some Page</title></head></html>"
        with patch.object(fetcher.session, "get", return_value=make_response(html)):
            fetcher.detect_and_fetch("nick", "#chan", "check https://example.com/page")
        bot.send_message.assert_called_once_with("#chan", "Some Page", max_wait=60)

    def test_no_url_does_not_send_message(self, fetcher, bot):
        fetcher.detect_and_fetch("nick", "#chan", "no links here")
        bot.send_message.assert_not_called()

    @pytest.mark.parametrize("link", ["http://[", "http://[::1", "http://[x]/", "http://a＃b/"])
    def test_a_link_that_does_not_parse_posts_nothing_and_raises_nothing(self, fetcher, bot, link):
        with patch.object(fetcher.session, "get") as mock_get:
            fetcher.detect_and_fetch("nick", "#chan", f"see {link}")
        mock_get.assert_not_called()
        bot.send_message.assert_not_called()

    def test_one_failing_link_does_not_stop_the_others(self, fetcher, bot, capsys):
        with patch.object(fetcher, "get_title", side_effect=[RuntimeError("boom"), "Second"]):
            fetcher.detect_and_fetch("nick", "#chan", "https://a.example/ https://b.example/")
        bot.send_message.assert_called_once_with("#chan", "Second", max_wait=60)
        assert "URL title: failed: RuntimeError" in capsys.readouterr().out

    def test_blacklisted_url_does_not_send_message(self, fetcher, bot):
        with patch.object(fetcher.session, "get") as mock_get:
            fetcher.detect_and_fetch("nick", "#chan", "https://x.com/post")
        mock_get.assert_not_called()
        bot.send_message.assert_not_called()


def wait_until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


class TestOffTheListenerThread:
    """A slow page must not hold the thread that reads the IRC socket and answers the server's PING (#83).
    Every blocking fetch below waits on an Event with a timeout, so a regression fails instead of hanging."""

    @pytest.fixture
    def release(self):
        event = threading.Event()
        yield event
        event.set()  # lets any fetch still blocked finish

    def blocking(self, release, title="Late"):
        def get_title(url):
            release.wait(timeout=5)
            return title
        return get_title

    def test_submit_returns_at_once_while_the_fetch_is_slow(self, fetcher, bot, release):
        with patch.object(fetcher, "get_title", side_effect=self.blocking(release)):
            started = time.monotonic()
            fetcher.submit("nick", "#chan", "https://slow.example/")
            assert time.monotonic() - started < 1
            bot.send_message.assert_not_called()
            release.set()
            assert wait_until(lambda: bot.send_message.called)
        bot.send_message.assert_called_once_with("#chan", "Late", max_wait=60)

    def test_a_message_without_links_starts_no_worker(self, fetcher):
        fetcher.submit("nick", "#chan", "no links here")
        assert fetcher._worker is None

    def test_at_most_three_links_of_a_message_are_fetched(self, fetcher, bot):
        links = " ".join(f"https://site{i}.example/" for i in range(5))
        with patch.object(fetcher, "get_title", return_value="T") as mock_title:
            fetcher.detect_and_fetch("nick", "#chan", links)
        assert [c.args[0] for c in mock_title.call_args_list] == [f"https://site{i}.example/" for i in range(3)]

    def test_a_link_that_overruns_its_budget_is_given_up(self, fetcher, bot, release, capsys, monkeypatch):
        monkeypatch.setattr(URLFetcher, "LINK_BUDGET_SECONDS", 0.2)
        with patch.object(fetcher, "get_title", side_effect=self.blocking(release)):
            started = time.monotonic()
            fetcher.detect_and_fetch("nick", "#chan", "https://drip.example/page")
            assert time.monotonic() - started < 2
        bot.send_message.assert_not_called()
        assert "URL title: gave up after 0.2 s on drip.example" in capsys.readouterr().out

    def test_the_title_of_a_given_up_fetch_is_never_posted(self, fetcher, bot, release, monkeypatch):
        monkeypatch.setattr(URLFetcher, "LINK_BUDGET_SECONDS", 0.2)
        with patch.object(fetcher, "get_title", side_effect=self.blocking(release)):
            fetcher.detect_and_fetch("nick", "#chan", "https://drip.example/")
            release.set()
            assert wait_until(lambda: not any(t.is_alive() for t in fetcher._abandoned))
        bot.send_message.assert_not_called()

    def test_while_too_many_fetches_hang_new_links_are_skipped(self, fetcher, bot, release, capsys, monkeypatch):
        monkeypatch.setattr(URLFetcher, "LINK_BUDGET_SECONDS", 0.1)
        monkeypatch.setattr(URLFetcher, "MAX_ABANDONED_FETCHES", 2)
        with patch.object(fetcher, "get_title", side_effect=self.blocking(release)) as mock_title:
            fetcher.detect_and_fetch("nick", "#chan", "https://a.example/ https://b.example/ https://c.example/")
        assert mock_title.call_count == 2
        assert "URL title: skipping a link, 2 slow fetches still running" in capsys.readouterr().out

    def test_the_journal_names_the_host_or_says_it_does_not_parse(self, fetcher):
        assert fetcher._host_for_log("https://Example.com/x?token=1") == "example.com"
        assert fetcher._host_for_log("http://[") == "an address that does not parse"

    def test_a_failure_after_the_fetch_does_not_stop_the_worker(self, fetcher, bot, capsys):
        bot.send_message.side_effect = [RuntimeError("boom"), None]
        with patch.object(fetcher, "get_title", side_effect=["First", "Second"]):
            fetcher.submit("nick", "#chan", "https://a.example/")
            fetcher.submit("nick", "#chan", "https://b.example/")
            assert wait_until(lambda: bot.send_message.call_count == 2)
        assert fetcher._worker.is_alive()
        assert "URL title: failed to post the titles of a message in #chan: RuntimeError" in capsys.readouterr().out

    def test_a_full_queue_drops_new_messages(self, fetcher, release, capsys, monkeypatch):
        monkeypatch.setattr(URLFetcher, "MAX_PENDING_MESSAGES", 1)
        fetcher._pending = queue.Queue(maxsize=1)
        with patch.object(fetcher, "get_title", side_effect=self.blocking(release)):
            fetcher.submit("nick", "#chan", "https://a.example/")  # taken by the worker, which then blocks
            assert wait_until(lambda: fetcher._pending.empty())
            fetcher.submit("nick", "#chan", "https://b.example/")  # waits in the queue
            fetcher.submit("nick", "#chan", "https://c.example/")  # no room
        assert "URL title: busy, skipping the links of a message in #chan" in capsys.readouterr().out


class TestAGivenUpFetchIsEnded:
    """A read timeout is per read, so a server that sends a byte now and then kept a given-up fetch running for
    ever; enough of those skipped every link in every channel (#88). The budget now shuts its connections down.
    Every wait below has a deadline, so a regression fails instead of hanging."""

    @pytest.fixture
    def dripping_server(self, monkeypatch):
        """A loopback server that answers a request with one header byte every 0.1 s, for up to 30 s."""
        monkeypatch.setattr(url_fetcher, "_is_public_address", lambda address: True)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        ended = threading.Event()

        def serve():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                conn.recv(4096)
                for byte in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 300:
                    conn.send(bytes([byte]))
                    time.sleep(0.1)
            except OSError:
                ended.set()  # the client shut the connection down
            finally:
                conn.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        yield listener.getsockname()[1], ended
        listener.close()
        thread.join(timeout=35)

    def test_the_fetch_thread_ends_once_its_budget_is_spent(self, fetcher, bot, dripping_server, monkeypatch):
        port, ended = dripping_server
        monkeypatch.setattr(URLFetcher, "LINK_BUDGET_SECONDS", 0.5)
        fetcher.detect_and_fetch("nick", "#chan", f"http://127.0.0.1:{port}/")
        assert wait_until(lambda: not any(t.is_alive() for t in fetcher._abandoned), seconds=3)
        assert ended.wait(timeout=3)
        bot.send_message.assert_not_called()

    def test_a_link_to_the_same_host_does_not_reuse_the_last_links_connection(self, fetcher, monkeypatch):
        """A reused keep-alive connection skips _new_conn, so the fetch could not register it and the budget
        could not end it (found by the 2026-11-18 audit): every link gets a connection of its own."""
        monkeypatch.setattr(url_fetcher, "_is_public_address", lambda address: True)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        accepted = []

        def serve():
            body = b"<title>Kept alive</title>"
            answer = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: keep-alive\r\n\r\n%s" % (len(body), body)
            while len(accepted) < 2:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                accepted.append(conn)
                conn.settimeout(5)
                try:
                    while conn.recv(4096):  # answers every request on this connection the same way
                        conn.sendall(answer)
                except OSError:
                    pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            port = listener.getsockname()[1]
            assert fetcher._title_within_budget(f"http://127.0.0.1:{port}/a") == "Kept alive"
            assert fetcher._title_within_budget(f"http://127.0.0.1:{port}/b") == "Kept alive"
            assert len(accepted) == 2
        finally:
            listener.close()
            for conn in accepted:
                conn.close()
            thread.join(timeout=10)

    def test_a_given_up_fetch_stops_trying_further_addresses(self, fetcher, monkeypatch):
        """A name with many addresses that never answer used to keep a given-up fetch connecting for one
        connect timeout per address (#89). Every connect here times out after 0.2 s; there are 20 addresses."""
        monkeypatch.setattr(url_fetcher, "DEFAULT_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(URLFetcher, "LINK_BUDGET_SECONDS", 0.5)
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"93.184.216.{i}", 80)) for i in range(1, 21)]

        def getaddrinfo(host, port, *args, **kwargs):  # a literal address resolves to itself, as for real
            return [a for a in addresses if a[4][0] == host] or addresses

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        attempts = []

        def connect(sock, address):
            attempts.append(address)
            time.sleep(0.2)
            raise TimeoutError("timed out")

        monkeypatch.setattr(socket.socket, "connect", connect)
        assert fetcher._title_within_budget("http://many.example/") is None
        assert wait_until(lambda: not any(t.is_alive() for t in fetcher._abandoned), seconds=1)
        assert len(attempts) < 10

    def test_every_address_is_tried_until_one_answers(self, fetcher, monkeypatch):
        """The connect loop is the bot's own now; it must still fall back like urllib3's (e.g. IPv6 to IPv4)."""
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"93.184.216.{i}", 80)) for i in (1, 2)]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: addresses)
        tried = []

        def create_connection(address, *args, **kwargs):
            tried.append(address)
            if address[0].endswith(".1"):
                raise ConnectionRefusedError("refused")
            return MagicMock()

        monkeypatch.setattr(url_fetcher.urllib3.util.connection, "create_connection", create_connection)
        conn = url_fetcher._PublicPeerHTTPConnection("example.com", 80)
        url_fetcher._CancellableConnectMixin._new_conn(conn)
        assert tried == [("93.184.216.1", 80), ("93.184.216.2", 80)]

    def test_when_no_address_answers_the_errors_are_urllib3s_own(self, monkeypatch):
        from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
        conn = url_fetcher._PublicPeerHTTPConnection("example.com", 80)
        one = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.1", 80))]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: one)
        for raised, expected in ((TimeoutError("timed out"), ConnectTimeoutError),
                                 (ConnectionRefusedError("refused"), NewConnectionError)):
            def create_connection(*args, raised=raised, **kwargs):
                raise raised
            monkeypatch.setattr(url_fetcher.urllib3.util.connection, "create_connection", create_connection)
            with pytest.raises(expected):
                url_fetcher._CancellableConnectMixin._new_conn(conn)

        def no_name(*args, **kwargs):
            raise socket.gaierror("no such name")

        monkeypatch.setattr(socket, "getaddrinfo", no_name)
        with pytest.raises(NameResolutionError):
            url_fetcher._CancellableConnectMixin._new_conn(conn)
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [])
        with pytest.raises(NewConnectionError):
            url_fetcher._CancellableConnectMixin._new_conn(conn)

    def test_a_connection_opened_after_the_cancel_is_shut_down_at_once(self):
        near, far = socket.socketpair()
        connections = url_fetcher._FetchConnections()
        try:
            connections.cancel()
            connections.add(near)
            far.settimeout(2)
            assert far.recv(1) == b""  # the other end sees the connection end
        finally:
            connections.close()  # as the fetch does when it ends: the duplicate is released
            near.close()
            far.close()

    def test_a_connection_already_gone_does_not_stop_the_cancel(self):
        gone, live = MagicMock(), MagicMock()
        gone.dup.return_value.shutdown.side_effect = OSError("not connected")
        connections = url_fetcher._FetchConnections()
        connections.add(gone)
        connections.add(live)
        connections.cancel()
        live.dup.return_value.shutdown.assert_called_once_with(socket.SHUT_RDWR)

    def test_a_fetch_that_ends_in_time_releases_its_duplicates_and_leaves_the_connection_alone(self):
        near, far = socket.socketpair()
        try:
            connections = url_fetcher._FetchConnections()
            connections.add(near)
            connections.close()
            connections.cancel()  # too late to touch anything
            near.sendall(b"x")
            far.settimeout(2)
            assert far.recv(1) == b"x"
            assert connections._sockets == []
        finally:
            near.close()
            far.close()


class TestTrimMessage:
    def test_short_message_unchanged(self, fetcher):
        assert fetcher.trim_message("short") == "short"

    def test_long_message_is_trimmed_with_ellipsis(self, fetcher):
        text = "a" * 400
        result = fetcher.trim_message(text)
        assert len(result) == fetcher.MAX_TITLE_LENGTH
        assert result.endswith("...")

    def test_a_title_of_four_byte_characters_is_cut_to_the_byte_limit_on_a_whole_character(self, fetcher):
        result = fetcher.trim_message("\U0001F600" * 300)
        assert len(result.encode("utf-8")) <= fetcher.MAX_TITLE_BYTES
        assert result.endswith("...") and set(result[:-3]) == {"\U0001F600"}  # nothing half-cut

    def test_an_ordinary_finnish_title_is_unchanged(self, fetcher):
        text = "Ääniä ja öitä " * 10  # 140 characters, 170 bytes: within both limits
        assert fetcher.trim_message(text) == text

    def test_the_byte_limit_is_exact(self, fetcher):
        at_limit = "ä" * 100 + "a" * 180  # 280 characters, exactly MAX_TITLE_BYTES bytes
        assert len(at_limit.encode("utf-8")) == fetcher.MAX_TITLE_BYTES
        assert fetcher.trim_message(at_limit) == at_limit
        over = "ä" * 100 + "a" * 181  # one byte more
        result = fetcher.trim_message(over)
        assert result != over and result.endswith("...") and len(result.encode("utf-8")) <= fetcher.MAX_TITLE_BYTES
