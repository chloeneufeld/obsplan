"""Plain-language network errors, and the survey warning summary."""
import ssl

import requests

from obsplan.net import describe
from obsplan.surveys.legacy import summarize_errors


def test_certificate_error_is_explained():
    inner = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate (_ssl.c:1010)")
    e = requests.exceptions.SSLError(requests.packages.urllib3.exceptions.MaxRetryError(None, "/viewer", inner))
    m = describe(e, "legacysurvey.org")
    assert "security certificate" in m and "legacysurvey.org" in m and "self-signed" not in m
    assert len(m) < 260


def test_other_errors():
    assert "took too long" in describe(requests.exceptions.ReadTimeout("Read timed out. (read timeout=20)"), "NED")
    assert "no internet" in describe(requests.exceptions.ConnectionError("[Errno 8] nodename nor servname provided, or not known"), "x.org")


def test_summary_is_one_line_when_every_layer_failed_the_same_way():
    same = [f"ls-dr{k}: no internet connection (couldn't find legacysurvey.org)" for k in (11, 10, 9)]
    assert summarize_errors(same) == ["No survey image: no internet connection (couldn't find legacysurvey.org)"]
    mixed = ["ls-dr11: no coverage", "ls-dr10: took too long"]
    assert summarize_errors(mixed)[0].startswith("No survey image") and len(summarize_errors(mixed)) == 3
