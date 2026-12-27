"""agent.redact finds a secret however a program wrote it: percent-encoded, escaped in JSON or a page, or in a login's header."""

import base64
import json
from urllib.parse import quote

import pytest

from whitney.agent import address_secrets, other_secrets, provider_secrets, proxy_secrets, redact

KEY = "made+up/key=0123456789"  # as keys in base64 are


@pytest.mark.parametrize("written", [
    quote(KEY, safe=""), quote(KEY, safe="").lower(), quote(KEY),
    KEY.replace("+", r"\u002B").replace("=", r"\u003d"),  # as .NET and Go write it in JSON
    KEY.replace("/", r"\/"),  # as PHP does
    KEY.replace("+", "&#43;").replace("=", "&#61;"),
    KEY.replace("+", "&#x2B;").replace("=", "&#x3d;"),
    KEY.replace("+", "&#043;").replace("=", "&#X003D;"),
    "".join(f"%{ord(character):02X}" for character in KEY),
], ids=["in an address", "in lower case", "with its slash kept", "in JSON", "with its slash escaped", "in a page", "in a page in hex", "in a page with zeros", "all of it encoded"])  # fmt: skip
def test_a_key_is_redacted_however_its_characters_are_written(written):
    printed = f"GET /v1?key={written} refused"

    assert redact(printed, [KEY]) == "GET /v1?key=[redacted] refused"
    event = redact(json.dumps({"output": json.dumps({"said": printed})}), [KEY])  # what a tool printed, in an event of the harness's
    assert json.loads(json.loads(event)["output"]) == {"said": "GET /v1?key=[redacted] refused"}


@pytest.mark.parametrize("written", ["made&amp;up&lt;key&#39;0123", "made&AMP;up&LT;key&apos;0123"])
def test_a_key_is_redacted_from_a_page_that_writes_its_characters_by_name(written):
    assert redact(f"<b>{written}</b> R&amp;D", ["made&up<key'0123"]) == "<b>[redacted]</b> R&amp;D"


def test_an_encoded_key_is_redacted_from_a_text_that_has_it_plain_too():
    assert redact(f"{KEY} {quote(KEY, safe='')} {KEY}", [KEY]) == "[redacted] [redacted] [redacted]"


def test_a_stand_in_for_a_key_is_replaced_once_even_when_it_is_the_word_that_replaces_it():
    assert redact("key=redacted", ["redacted"]) == "key=[redacted]"


def test_an_encoded_key_that_starts_with_another_is_redacted_whole():
    longer = "made-up-0123+the-rest"

    assert redact(f"a={quote(longer)}&b=made-up-0123", ["made-up-0123", longer]) == "a=[redacted]&b=[redacted]"


def test_the_backslashes_before_an_encoded_key_dont_break_the_event_it_is_in():
    said = "\\" * 9 + KEY.replace("+", "%2B")

    assert json.loads(redact(json.dumps({"output": said}), [KEY])) == {"output": "[redacted]"}


def test_what_stands_before_a_key_written_as_it_is_is_kept():
    assert redact(r'{"output": "C:\\/made+up/key"}', ["/made+up/key"]) == r'{"output": "C:\\[redacted]"}'


def test_text_that_only_looks_encoded_is_kept():
    printed = r"100% of C:\users &#9; %zz \u12 made%2Bup/other=0123456789 &#999999;"

    assert redact(printed, [KEY]) == printed


@pytest.mark.parametrize("header", ["ApiKey made-up-key-0123456789", "Splunk  made-up-key-0123456789", "Bearer made-up-key-0123456789"])
def test_a_key_is_redacted_without_any_scheme_before_it(header):
    assert redact("401 for key made-up-key-0123456789", [header]) == "401 for key [redacted]"


def test_a_key_that_ends_in_equals_signs_is_found_in_the_query_of_an_address():
    padded = "made-up-0123=="
    provider = {"options": {"baseURL": f"https://llm.example/v1?version=2&api_key={padded}"}}

    assert redact(f"sent {padded}", provider_secrets({"provider": {"p": provider}}, {})) == "sent [redacted]"


@pytest.mark.parametrize("stored", ["a1b2-c3d4\n", "a1b2-c3d4\r\n", "\ta1b2-c3d4", "Bearer a1b2-c3d4\n"], ids=["line break", "Windows line break", "tab", "after a scheme"])
def test_a_short_key_is_redacted_without_the_line_break_or_tab_it_was_stored_with(stored):
    said = json.dumps({"output": "the agent wrote a1b2-c3d4 here, and a1b2-c3d4"})

    assert json.loads(redact(said, [stored])) == {"output": "the agent wrote [redacted] here, and [redacted]"}


def test_a_value_too_short_for_a_key_without_the_spaces_around_it_is_kept():
    assert redact("step a1b2-c3 of the plan", [" a1b2-c3\n"]) == "step a1b2-c3 of the plan"


@pytest.mark.parametrize("secrets", [
    lambda: other_secrets({"API_TOKEN": "disabled\n"}),
    lambda: other_secrets({"DEPLOY_KEY": "/dev/null\n"}),
    lambda: address_secrets({"OPENAI_BASE_URL": "https://llm.example/v1/gpt-4o-mini\n"}),
    lambda: provider_secrets({"provider": {"p": {"options": {"headers": {"X-Team": "Platform\n"}}}}}, {}),
], ids=["a word", "a path", "a model in an address", "a header"])  # fmt: skip
def test_what_is_no_key_is_kept_though_it_was_stored_with_a_line_break_or_a_space(secrets):
    said = "The Platform team disabled gpt-4o-mini, and wrote to /dev/null"

    assert redact(said, secrets()) == said


@pytest.mark.parametrize("name", ["DATABASE_URL", "HTTPS_PROXY"])
@pytest.mark.parametrize("before, after", [(" ", ""), ("\n", "\n")], ids=["space", "line breaks"])
def test_the_login_in_an_address_stored_with_space_around_it_is_redacted(name, before, after):
    secrets = other_secrets({name: f"{before}http://alice:made-up-pw-99@llm.example/x{after}"})

    assert redact("signed in as alice:made-up-pw-99@llm.example", secrets) == "signed in as [redacted]"


@pytest.mark.parametrize("setting", [
    {"apiKeys": ["made-up-0123"]}, {"AUTH_TOKENS": {"first": "made-up-0123"}},
    {"headers": {"X-Any": "made-up-{env:NOT_SET}0123"}},  # Kilo puts nothing in for a variable that isn't set
], ids=["one of several keys", "one of several tokens by name", "one written around a variable that isn't set"])  # fmt: skip
def test_a_key_is_found_in_a_setting_that_holds_more_than_a_key(setting):
    secrets = provider_secrets({"provider": {"p": {"options": setting}}}, {})

    assert redact("sent made-up-0123", secrets) == "sent [redacted]"


def test_words_after_the_first_in_a_header_that_is_no_key_are_kept():
    assert redact("in eu west 2026, by Data Platform", ["Region eu west 2026", "Team Data Platform"]) == "in eu west 2026, by Data Platform"


def test_a_few_plain_words_after_a_scheme_are_kept_on_their_own():
    assert redact("Data Platform sent Token Data Platform", ["Token Data Platform"]) == "Data Platform sent [redacted]"


# The login of a proxy, or of any other URL


@pytest.mark.parametrize("in_the_url, sent", [
    ("eve:pw", "eve:pw"),  # a header of 8 characters or more hides the shortest password
    ("eve:p%40ss-word-0123", "eve:p@ss-word-0123"),  # curl decodes it first
    ("eve:p%40ss-word-0123", "eve:p%40ss-word-0123"),
    ("made-up-token-0123", "made-up-token-0123:"),
    ("u:p", "u:p"),
])
def test_the_header_a_request_sends_a_urls_login_in_is_redacted(in_the_url, sent):
    printed = f"> CONNECT api.example:443 HTTP/1.1\n> Proxy-Authorization: Basic {base64.b64encode(sent.encode()).decode()}\n> Host: x"

    assert redact(printed, proxy_secrets({"HTTPS_PROXY": f"http://{in_the_url}@proxy.example:3128"})) == (
        "> CONNECT api.example:443 HTTP/1.1\n> Proxy-Authorization: [redacted]\n> Host: x"
    )


@pytest.mark.parametrize("printed", ["p@ss-word-0123", "p%40ss-word-0123", "eve:p@ss-word-0123"])
def test_a_urls_password_is_redacted_on_its_own_and_decoded(printed):
    secrets = proxy_secrets({"HTTPS_PROXY": "http://eve:p%40ss-word-0123@proxy.example:3128"})

    assert redact(f"refused {printed}, sorry", secrets) == "refused [redacted], sorry"


def test_a_token_in_the_place_of_a_urls_user_is_redacted_on_its_own():
    [*secrets] = provider_secrets({"provider": {"p": {"options": {"baseURL": "https://made-up-token-0123@llm.example/v1"}}}})

    assert redact("token made-up-token-0123 has expired", secrets) == "token [redacted] has expired"


def test_a_urls_short_or_plain_password_and_its_user_are_kept_on_their_own():
    secrets = proxy_secrets({"HTTPS_PROXY": "http://long-user-name:platform@proxy.example", "HTTP_PROXY": "http://eve:pw@proxy.example"})
    printed = "the platform of long-user-name and eve, pw, at proxy.example"

    assert redact(printed, secrets) == printed


def test_part_of_a_key_with_an_at_sign_in_it_is_kept():
    assert redact("team-2026 has made-up-2026@key-0123", ["made-up-2026@key-0123", "made-up-2026@"]) == "team-2026 has [redacted]"
    assert redact("made-up-2026 is a name", ["made-up-2026@key-0123"]) == "made-up-2026 is a name"


def test_a_urls_login_that_isnt_utf8_is_still_redacted():
    login = b"eve:p\xffss-0123".decode("utf-8", "surrogateescape")  # as os.environ gives it
    sent = base64.b64encode(b"eve:p\xffss-0123").decode()

    assert redact(f"Basic {sent} for {login}", proxy_secrets({"HTTP_PROXY": f"http://{login}@proxy.example"})) == "[redacted] for [redacted]"
