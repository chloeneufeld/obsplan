"""Network helpers: trust the operating system's certificates, and say plainly why a download failed.

Python normally checks HTTPS certificates against its own bundled list (certifi). On university, VPN or company
networks, and with some antivirus "web protection", HTTPS traffic is re-signed by a local certificate that the
operating system (and so your browser) trusts but Python's list does not; every download then fails with
``CERTIFICATE_VERIFY_FAILED ... self-signed certificate``. :func:`use_system_certificates` makes Python use the
operating system's certificate store instead (macOS Keychain, Windows certificate store, Linux system CAs) via the
``truststore`` package, the same fix pip uses.

Set ``OBSPLAN_SYSTEM_CERTS=0`` to keep Python's own list. ``REQUESTS_CA_BUNDLE`` / ``SSL_CERT_FILE`` still work for a
certificate file your IT department gives you.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("obsplan.net")
_state = {"done": False, "system": False, "why": ""}


def use_system_certificates() -> bool:
    """Make HTTPS use the operating system's trusted certificates (idempotent). Returns True if active."""
    if _state["done"]:
        return _state["system"]
    _state["done"] = True
    if os.environ.get("OBSPLAN_SYSTEM_CERTS", "1").strip().lower() in ("0", "false", "no", "off"):
        _state["why"] = "turned off (OBSPLAN_SYSTEM_CERTS=0)"
        return False
    try:
        import truststore
        truststore.inject_into_ssl()
        _state["system"] = True
        _state["why"] = "operating system certificate store"
    except Exception as e:  # not installed, or unsupported Python: keep Python's own list
        _state["why"] = f"Python's bundled certificates (truststore unavailable: {type(e).__name__})"
        log.info("system certificates not used: %s", e)
    return _state["system"]


def certificate_source() -> str:
    return _state["why"] or "Python's bundled certificates"


def _chain(e: BaseException):
    seen = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        yield e
        e = e.__cause__ or e.__context__ or (e.args[0] if e.args and isinstance(e.args[0], BaseException) else None)


def describe(e: BaseException, host: str = "") -> str:
    """One short sentence for a failed request (the full error goes to the server log)."""
    text = " ".join(f"{type(x).__name__}: {x}" for x in _chain(e))
    where = f" {host}" if host else ""
    low = text.lower()
    if "certificate_verify_failed" in low or "sslcertverificationerror" in low or "certificate verify failed" in low:
        hint = ("your network or security software re-signs secure connections" if "self-signed" in low or "self signed" in low
                else "the certificate couldn't be checked")
        fix = (" Your computer doesn't trust it either; see Settings → Connection." if _state["system"] else
               " Run: pip install truststore (then obsplan trusts the same certificates as your browser).")
        return f"couldn't verify{where}'s security certificate: {hint}.{fix}"
    if "proxyerror" in low or "unable to connect to proxy" in low or "tunnel connection failed" in low:
        return f"a proxy refused the connection to{where} (check the HTTPS_PROXY setting, or ask your IT)"
    if "ssl" in low and ("eof" in low or "handshake" in low or "wrong version" in low):
        return f"the secure connection to{where} was interrupted (a firewall or proxy may be blocking it)"
    if "timed out" in low or "timeout" in low:
        return f"{where.strip() or 'the server'} took too long to answer"
    if any(k in low for k in ("name or service not known", "nodename nor servname", "getaddrinfo failed",
                              "temporary failure in name resolution", "failed to resolve", "no address associated")):
        return f"no internet connection (couldn't find{where})"
    if "connection refused" in low or "network is unreachable" in low or "connectionerror" in low:
        return f"couldn't connect to{where}"
    msg = str(e).strip().splitlines()[0] if str(e).strip() else ""
    return f"{type(e).__name__}: {msg[:140]}" if msg else type(e).__name__
