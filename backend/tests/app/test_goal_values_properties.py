"""Credentials written in a goal come back exactly, whatever characters they hold.

A wrong password makes a generated sign-in test fail on a good app, so these
are checked for every value Hypothesis can think of, not for a few examples:
real passwords contain "Pass", "user", "name", "/" and "http".
"""

import string

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from app.services.url_analyzer import NOT_A_USERNAME
from app.services.url_analyzer import URLAnalyzerService as U

# What a password token may hold in a goal: no spaces, quotes, commas or semicolons
# (they end it), no trailing "." (the end of the sentence), and not starting with
# ":" or "=" or being "is": "password :0" and "password is" read either way, to people too
_PW_CHARS = "".join(c for c in string.printable if c not in string.whitespace + "\"',;")
passwords = st.text(_PW_CHARS, min_size=1, max_size=40).filter(
    lambda p: not p.endswith(".") and p[0] not in ":=" and p.lower() != "is")
# A user name that is itself a goal keyword or glue word ("username is and password 0",
# "sign in as login with password: 0") reads either way: the parser leaves those out
_KEYWORD_USERS = NOT_A_USERNAME | {"pass", "user", "username", "login", "email"}
usernames = st.from_regex(r"[A-Za-z][\w.+-]{0,20}", fullmatch=True).filter(lambda u: u.lower() not in _KEYWORD_USERS)
_KEYWORDS = ("Pass", "password", "User", "username", "login", "Email", "name", "confirm", "is")


def _with_keywords(draw_text):
    return st.tuples(draw_text, st.sampled_from(_KEYWORDS), draw_text).map(lambda t: f"{t[0]}-{t[1]}-{t[2]}")


@settings(max_examples=400, deadline=None)  # no flaky timing on a busy CI runner
@given(user=usernames, password=passwords | _with_keywords(st.text(string.ascii_letters + string.digits, max_size=6)))
@example(user="ann", password="x-Password-1")
@example(user="ann", password="MyPass123")
@example(user="ann", password="a-http://b")
def test_a_user_and_password_pair_round_trips(user, password):
    got = U.prompt_values(f"log in with {user} / {password} and reach the account page")
    assert (got["username"], got["password"]) == (user, password.rstrip(".,;"))


@settings(max_examples=400, deadline=None)  # no flaky timing on a busy CI runner
@given(user=usernames, password=passwords | _with_keywords(st.text(string.ascii_letters + string.digits, max_size=6)))
@example(user="student", password="Pass-word-9")
@example(user="ann", password="My-User-9")
@example(user="ISA", password="0")  # a user name starting with a keyword is still a user name
def test_keyword_values_round_trip(user, password):
    for goal in (f"log in with username {user} and password {password}",
                 f"sign in as {user} with password: {password}",
                 f"user={user}, password={password}"):
        got = U.prompt_values(goal)
        assert (got.get("username"), got.get("password")) == (user, password), goal


@pytest.mark.parametrize(("goal", "expected"), [
    ('type "reset password now" in the search box', {"text": "reset password now"}),
    ('search for "user name lookup"', {"text": "user name lookup"}),
    ("log in with ann / x-Password-1", {"username": "ann", "password": "x-Password-1"}),
    ("sign up with ann@example.com, password Ab-Name-1 and confirm Ab-Name-1",
     {"username": "ann@example.com", "password": "Ab-Name-1", "confirm": "Ab-Name-1"}),
    ('log in with password "Secret-1"', {"password": "Secret-1", "text": "Secret-1"}),
])
def test_keywords_inside_values_are_not_keywords(goal, expected):
    assert U.prompt_values(goal) == expected
