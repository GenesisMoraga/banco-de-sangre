"""Assertions about database integrity, shared by integration and acceptance tests."""

from collections.abc import Callable

import pytest
from django.db import IntegrityError, transaction


def assert_violates(create: Callable[[], object], *constraints: str) -> None:
    """create() must fail on one of the named PostgreSQL constraints.

    Name every constraint the row violates: PostgreSQL reports only one of them. The test
    transaction stays usable afterwards.
    """
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        create()
    assert caught.value.__cause__.diag.constraint_name in constraints
