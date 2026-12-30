"""What installing a module brings: contracts to modules, all the way down."""

from __future__ import annotations

from skyloft.core.artifacts import Keyring, generate_key, load_private
from skyloft.core.shelf import Offer, plan, removal


def shelf(*offers: Offer) -> dict[str, Offer]:
    return {offer.id: offer for offer in offers}


def offer(name: str, requires=(), provides=(), **more) -> Offer:
    return Offer(
        name, name, version="1.0.0",
        requires={c: "^1.0" for c in requires}, provides={c: "1.0" for c in provides}, **more,
    )  # fmt: skip


def test_a_shared_need_is_installed_once_and_first() -> None:
    offers = shelf(
        offer("app", ["b", "c"]),
        offer("bee", ["d"], ["b"]),
        offer("sea", ["d"], ["c"]),
        offer("dee", [], ["d"]),
    )
    found = plan(["app"], offers, {})
    assert found.install == ["dee", "bee", "sea", "app"] and not found.problems
    assert found.needed_by == {"bee": ["app"], "dee": ["bee", "sea"], "sea": ["app"]}


def test_what_is_installed_is_shown_not_installed_again() -> None:
    offers = shelf(offer("app", ["b"]), offer("bee", ["d"], ["b"], installed="1.0.0"))
    offers["dee"] = offer("dee", [], ["d"], installed="1.0.0")
    provided = {"b": ("bee", "1.0"), "d": ("dee", "1.0")}
    found = plan(["app"], offers, provided)
    assert found.install == ["app"] and set(found.needed_by) == {"bee", "dee"}


def test_what_cannot_be() -> None:
    loop = shelf(offer("one", ["b"], ["a"]), offer("two", ["a"], ["b"]))
    assert "each needs the other" in plan(["one"], loop, {}).problems[0]

    alone = plan(["app"], shelf(offer("app", ["x"])), {})
    assert alone.problems == ["app needs x ^1.0, which no module offers."]

    old = shelf(offer("app", ["b"]), offer("bee", [], ["b"], installed="0.9.0"))
    assert "update bee first" in plan(["app"], old, {"b": ("bee", "0.9")}).problems[0]

    # Two needs, met by two modules that also do one same job.
    clash = shelf(
        offer("app", ["b", "c"]), offer("bee", [], ["b", "x"]), offer("sea", [], ["c", "x"])
    )
    assert "same job" in plan(["app"], clash, {}).problems[0]


def test_an_official_key_trusted_again_stays_official(tmp_path) -> None:
    private, _ = generate_key()
    (tmp_path / "k").write_text(private)
    public = load_private(tmp_path / "k").public_key()
    ring = Keyring()
    kid = ring.add(public, "official", "project")
    assert ring.add(public, "community", "me") == kid
    assert ring.keys[kid][1] == "official"


def test_several_at_once_share_what_they_need() -> None:
    offers = shelf(
        offer("one", ["d"]), offer("two", ["d"]), offer("dee", [], ["d"]), offer("doo", [], ["d"])
    )
    found = plan(["one", "two", "one"], offers, {})
    assert found.install == ["dee", "one", "two"] and found.choices == {"d": ["dee", "doo"]}
    # Asking for one of the possible ones is the answer: nothing left to choose.
    asked = plan(["one", "doo", "two"], offers, {})
    assert asked.install == ["doo", "one", "two"] and not asked.choices
    both = plan(["dee", "doo"], offers, {})
    assert both.problems == ["doo does the same job as dee: only one can be installed."]


def test_what_goes_with_a_removed_module() -> None:
    offers = shelf(
        offer("app", ["b"], installed="1"),
        offer("bee", ["d"], ["b"], installed="1"),
        offer("dee", [], ["d"], installed="1"),
        offer("alone", [], [], installed="1"),
        offer("elsewhere", ["d"]),
    )
    assert removal(["dee"], offers) == ["app", "bee", "dee"]
    assert removal(["alone", "app", "ghost"], offers) == ["alone", "app"]
    offers["two"] = offer("two", [], ["d"], installed="1")  # another one still does the job
    assert removal(["dee"], offers) == ["dee"]
