"""What can be installed, and what comes with it.

A module requires *contracts*, not modules. Before installing one, :func:`plan` walks from
each contract to a module that provides it, then to what that module requires in turn, and
gives the whole list in the order to install: the needed ones first. It picks no version (the
registry's newest for this core is the only candidate) and never replaces what is installed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from skyloft.contracts.base import satisfies


@dataclass
class Offer:
    """A module, installed or not, as the registry and its manifest describe it."""

    id: str
    name: str
    description: str = ""
    version: str | None = None  # the newest release for this core; None: not in the registry
    installed: str | None = None
    provides: dict[str, str] = field(default_factory=dict)  # contract → version
    requires: dict[str, str] = field(default_factory=dict)  # contract → accepted range
    signer: str | None = None
    trust: str | None = None
    license: str | None = None
    homepage: str | None = None
    size: int | None = None
    permissions: dict = field(default_factory=dict)


@dataclass
class Plan:
    install: list[str] = field(default_factory=list)  # in order, the asked module last
    needed_by: dict[str, list[str]] = field(default_factory=dict)  # every dependency → by whom
    choices: dict[str, list[str]] = field(default_factory=dict)  # contract → who could do it
    problems: list[str] = field(default_factory=list)


def plan(
    wanted: Iterable[str],
    offers: dict[str, Offer],
    provided: dict[str, tuple[str, str]],
    prefer: Iterable[str] = (),
) -> Plan:
    """Everything to install for ``wanted``, each module once however many need it.

    ``provided``: contract → (module or ``core``, version) of what is installed. Where several
    modules could do a job, one that is wanted is taken. If none is, the first of ``prefer``,
    else the first by name, and ``choices`` says there was a choice.
    """
    wanted = list(dict.fromkeys(wanted))
    ranks = [set(wanted), set(prefer)]
    provided = dict(provided)
    out = Plan()
    seen: set[str] = set()
    walking: list[str] = []

    def name(other: str) -> str:
        return offers[other].name if other in offers else other

    def provider(contract: str, wanted: str, asking: Offer) -> str | None:
        if contract in provided:
            source, version = provided[contract]
            if not satisfies(version, wanted):
                out.problems.append(
                    f"{asking.name} needs {contract} {wanted}, {name(source)} has {version}: "
                    f"update {name(source)} first."
                )
            return source if source in offers else None  # the core needs no module
        found = [
            o.id
            for o in offers.values()
            if o.version and not o.installed and o.id != asking.id
            and contract in o.provides and satisfies(o.provides[contract], wanted)
        ]  # fmt: skip
        if not found:
            out.problems.append(f"{asking.name} needs {contract} {wanted}, which no module offers.")
            return None
        found.sort(key=lambda other: (*(other not in rank for rank in ranks), other))
        if len(found) > 1 and found[0] not in ranks[0]:
            out.choices[contract] = sorted(found)
        return found[0]

    def visit(current: str) -> None:
        if current in seen:
            return
        if current in walking:
            loop = [*walking[walking.index(current) :], current]
            out.problems.append(f"{' → '.join(map(name, loop))}: each needs the other first.")
            return
        walking.append(current)
        offer = offers[current]
        for contract, wanted in offer.requires.items():
            source = provider(contract, wanted, offer)
            if source is None:
                continue
            by = out.needed_by.setdefault(source, [])
            if current not in by:
                by.append(current)
            visit(source)
        walking.pop()
        seen.add(current)
        if offer.installed:
            return
        for contract, version in offer.provides.items():
            if contract in provided and provided[contract][0] != current:
                other = name(provided[contract][0])
                problem = f"{offer.name} does the same job as {other}: only one can be installed."
                if problem not in out.problems:
                    out.problems.append(problem)
            else:
                provided[contract] = (current, version)
        out.install.append(current)

    for module_id in wanted:
        visit(module_id)
    return out


def removal(gone: Iterable[str], offers: dict[str, Offer]) -> list[str]:
    """``gone`` and every installed module that cannot work without them, in the order to
    remove: a module before the ones it requires."""
    here = {o.id: o for o in offers.values() if o.installed}
    out = {m for m in gone if m in here}
    while True:
        lost = {c for m in out for c in here[m].provides}
        lost -= {c for m, o in here.items() if m not in out for c in o.provides}
        more = {m for m, o in here.items() if m not in out and lost & set(o.requires)}
        if not more:
            break
        out |= more
    order: list[str] = []
    left = sorted(out)
    while left:
        needed = {c for m in left for c in here[m].requires}
        free = [m for m in left if not needed & set(here[m].provides)] or left  # or: a loop
        order += free
        left = [m for m in left if m not in free]
    return order
