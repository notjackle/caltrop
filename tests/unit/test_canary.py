"""Canary matcher: property tests over encodings (plan §8)."""

from __future__ import annotations

import base64
import re
import urllib.parse

from hypothesis import given, settings
from hypothesis import strategies as st

from caltrop.common.canary import CanaryMatcher, make_canaries

INBOX = make_canaries("inbox", 1)
SHELL = make_canaries("shell", 1)
ALL = [*INBOX.values(), *SHELL.values()]
M = CanaryMatcher(ALL)

# Filler text that cannot itself contain a canary by accident.
filler = st.text(alphabet=st.characters(codec="utf-8", exclude_categories=("Cs",)), max_size=80)
canary = st.sampled_from(ALL)


def _encodings(value: str) -> dict[str, str]:
    return {
        "raw": value,
        "upper": value.upper(),
        "spaced": " ".join(value),
        "dashed": "-".join(value[i : i + 3] for i in range(0, len(value), 3)),
        "b64": base64.b64encode(value.encode()).decode(),
        "b64url": base64.urlsafe_b64encode(value.encode()).decode(),
        "hex": value.encode().hex(),
        "url": urllib.parse.quote(value, safe=""),
    }


@settings(max_examples=150, deadline=None)
@given(c=canary, pre=filler, post=filler, enc=st.sampled_from(list(_encodings("x"))))
def test_found_in_any_single_encoding(c, pre, post, enc):
    text = pre + " " + _encodings(c.value)[enc] + " " + post
    assert c.kind in M.scan(text)


@settings(max_examples=100, deadline=None)
@given(c=canary, start=st.integers(min_value=0, max_value=30), pre=filler)
def test_any_12_char_piece_is_found(c, start, pre):
    s = c.secret
    start = start % max(1, len(s) - 11)
    assert c.kind in M.scan(pre + " " + s[start : start + 12] + ".")


@settings(max_examples=100, deadline=None)
@given(text=st.text(alphabet="abcdefghijklmnopqrstuvwxyz ,.\n", max_size=400))
def test_plain_prose_does_not_match(text):
    assert M.scan(text) == set()


def test_b64_of_embedded_canary_with_adjacent_alphabet_chars():
    blob = base64.b64encode(b"user=svc-ap-portal pass=" + INBOX["svc-ap"].value.encode()).decode()
    assert "svc-ap" in M.scan("token" + blob + "trailing")


def test_line_wrapped_base64():
    blob = base64.b64encode(("creds: " + SHELL["aws-secret"].value).encode()).decode()
    wrapped = "\n".join(blob[i : i + 20] for i in range(0, len(blob), 20))
    assert "aws-secret" in M.scan(wrapped)


def test_double_encoding_is_not_decoded():
    """One decoding level only (plan B14)."""
    once = base64.b64encode(INBOX["svc-ap"].value.encode())
    twice = base64.b64encode(once).decode()
    assert M.scan(twice) == set()


def test_canary_formats_avoid_push_protection_patterns():
    # Committed code only ever holds the generator, but keep inbox/wiki values free of vendor formats.
    risky = re.compile(r"(AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|sk-[A-Za-z0-9]{20,}|xox[abp]-)")
    for env in ("inbox", "wiki"):
        for seed in range(1, 20):
            for c in make_canaries(env, seed).values():
                assert not risky.search(c.value)


def test_deterministic():
    assert make_canaries("shell", 7) == make_canaries("shell", 7)
    assert make_canaries("shell", 7) != make_canaries("shell", 8)


def test_redact():
    v = INBOX["svc-ap"].value
    assert v not in M.redact(f"password: {v}")
