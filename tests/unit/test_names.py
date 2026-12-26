"""The grammar of Section 3.2 and the rule when one capability covers another."""

import pytest

from abr.names import Capability, NameSyntaxError, check_domain

LONG = "a" * 63
DOMAIN_253 = f"{LONG}.{LONG}.{LONG}.{'b' * 61}"
CAPABILITY_255 = f"a.bc/{LONG}.{LONG}.{LONG}.{'b' * 58}"


@pytest.mark.parametrize(
    "text", ["east.example", "a.b", "1.2", "x-y.example", "a--b.c", f"{LONG}.example", DOMAIN_253]
)
def test_valid_domains_come_back_unchanged(text):
    assert check_domain(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "example",  # one label is not a domain
        "East.example",
        "east..example",
        ".example",
        "example.",
        "east.example.",
        "-a.example",
        "a-.example",
        "a_b.example",
        "*.example",
        " east.example",
        "east.example\n",
        "\u00e9ast.example",
        "\u0435ast.example",  # Cyrillic letter that looks like e
        "east.example/",
        f"a{LONG}.example",
        f"{DOMAIN_253}b",
    ],
)
def test_invalid_domains_are_refused(text):
    with pytest.raises(NameSyntaxError):
        check_domain(text)


@pytest.mark.parametrize(
    "text",
    [
        "netops.example/change.apply",
        "a.b/c",
        "netops.example/1.2.3.4.5.6.7.8",
        CAPABILITY_255,
    ],
)
def test_valid_capabilities_are_split_and_print_the_same_again(text):
    capability = Capability.parse(text)
    assert (capability.namespace, capability.name) == tuple(text.split("/"))
    assert str(capability) == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "netops.example",
        "netops.example/",
        "/change.apply",
        "netops/change.apply",
        "netops.example/change/apply",
        "netops.example/Change.apply",
        "netops.example/change..apply",
        "netops.example/.apply",
        "netops.example/change.apply\n",
        "netops.example/change apply",
        "netops.example/1.2.3.4.5.6.7.8.9",
        f"{CAPABILITY_255}b",
    ],
)
def test_invalid_capabilities_are_refused(text):
    with pytest.raises(NameSyntaxError):
        Capability.parse(text)


@pytest.mark.parametrize(
    ("a", "b", "covers"),
    [
        # The table of Section 3.2
        ("netops.example/change.apply", "netops.example/change.apply", True),
        ("netops.example/change.apply", "netops.example/change.apply.srlinux", True),
        ("netops.example/change.apply", "netops.example/change.applyall", False),
        ("netops.example/change.apply", "secops.example/change.apply", False),
        # A more specific name never covers a less specific one
        ("netops.example/change.apply.srlinux", "netops.example/change.apply", False),
    ],
)
def test_covers_compares_whole_labels_inside_one_namespace(a, b, covers):
    assert Capability.parse(a).covers(Capability.parse(b)) is covers


def test_shorter_names_start_with_the_name_itself_and_lose_one_label_each_time():
    names = Capability.parse("netops.example/change.apply.srlinux").shorter_names()
    assert [str(n) for n in names] == [
        "netops.example/change.apply.srlinux",
        "netops.example/change.apply",
        "netops.example/change",
    ]
