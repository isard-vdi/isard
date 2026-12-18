"""URL validation to prevent SSRF attacks."""

import ipaddress
import socket
from urllib.parse import urljoin, urlparse


def is_internal_address(address):
    """True unless ``address`` is globally routable."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return True
    return not ip.is_global or ip.is_reserved or ip.is_multicast


def resolve_public_address(url):
    """Return ``(hostname, port, addresses)`` to connect to, refusing any internal resolution."""
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"URL {url} has no host")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        results = socket.getaddrinfo(
            hostname, port, socket.AF_UNSPEC, socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise ValueError(f"URL {url} does not resolve") from exc
    addresses = [sockaddr[0] for _, _, _, _, sockaddr in results]
    for address in addresses:
        if is_internal_address(address):
            raise ValueError(f"URL {url} resolves to internal address {address}")
    if not addresses:
        raise ValueError(f"URL {url} does not resolve")
    return hostname, port, list(dict.fromkeys(addresses))


def validate_url_not_internal(url):
    """Reject URLs that resolve to any address that is not globally routable."""
    if not url:
        return
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return
    try:
        results = socket.getaddrinfo(
            hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM
        )
        for _, _, _, _, sockaddr in results:
            if is_internal_address(sockaddr[0]):
                raise ValueError(
                    f"URL {url} resolves to internal address {sockaddr[0]}"
                )
    except socket.gaierror:
        pass  # DNS resolution failed — allow (will fail on actual request)


def validate_url_scheme(url, allowed_schemes=("http", "https")):
    """Reject URLs with non-allowed schemes (e.g. javascript:, data:)."""
    if not url:
        return
    parsed = urlparse(url.strip())
    if parsed.scheme and parsed.scheme.lower() not in allowed_schemes:
        raise ValueError(f"Invalid URL scheme: {parsed.scheme}")


class TooManyRedirectsError(RuntimeError):
    pass


def safe_requests_get_with_redirect_validation(
    requests_module, url, max_redirects=5, **kwargs
):
    """Like ``requests.get(allow_redirects=True)`` but re-validate the
    target against ``validate_url_not_internal`` at every hop, so a
    public URL cannot redirect into a private/loopback address.

    ``requests_module`` is injected so the helper stays decoupled from
    ``requests`` (tests can stub it). Other kwargs pass through to
    ``get``. Raises ``ValueError`` if any hop is internal,
    ``TooManyRedirectsError`` if the chain exceeds ``max_redirects``.
    """
    current_url = url
    for _ in range(max_redirects + 1):
        validate_url_not_internal(current_url)
        # Interpose validation per hop: never let requests auto-follow.
        resp = requests_module.get(current_url, **{**kwargs, "allow_redirects": False})
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        next_url = resp.headers.get("Location") or ""
        if not next_url:
            return resp
        next_url = urljoin(current_url, next_url)  # may be relative
        try:
            resp.close()
        except Exception:
            pass
        current_url = next_url
    raise TooManyRedirectsError(f"Too many redirects ({max_redirects}) following {url}")
