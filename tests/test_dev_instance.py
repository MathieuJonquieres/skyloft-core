"""The dev sandbox must refuse to write outside the checkout."""

from __future__ import annotations

import pytest

from scripts.dev_instance import REPO, resolve_home


def test_relative_home_stays_inside_the_repo():
    assert resolve_home(".dev").is_relative_to(REPO)


def test_absolute_home_inside_the_repo_is_accepted():
    assert resolve_home(str(REPO / "tmp-sandbox")).is_relative_to(REPO)


def test_the_repository_root_is_refused():
    with pytest.raises(SystemExit):
        resolve_home(str(REPO))


def test_a_path_outside_the_repo_is_refused():
    with pytest.raises(SystemExit):
        resolve_home(str(REPO.parent / "somewhere-else"))
