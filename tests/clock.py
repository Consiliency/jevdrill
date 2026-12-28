"""A test clock for calls that run under the product's real deadline.

`Application.route` and `Application.discover` allow themselves at most five seconds of
`monotonic()`, and the storage they use keeps that deadline. On a slow machine a test whose
subject is something else then fails with `storage deadline expired` (Consiliency/jevdrill#197).
`still_clock` keeps the product's deadline as it is and gives the product a clock that stands
still, so that only a test that moves the clock can reach the deadline. It is not for a test of
the deadline on the real clock.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic

import pytest

# Every module that reads `monotonic` on the way through `route` or `discover`. They change
# together: a deadline made on one clock means nothing on another.
MODULES = tuple(
    "jevdrill." + name
    for name in ("application", "context", "integrations.jev", "inventory", "storage")
)


class Clock:
    def __init__(self) -> None:
        self.now = monotonic()

    def __call__(self) -> float:
        return self.now


@contextmanager
def still_clock() -> Iterator[Clock]:
    """The clock the product reads until the block ends; a test may move its `now`.

    A deadline a call leaves in `storage.deadline` was made on this clock: a caller that goes on
    using the storage after the block sets it to None."""
    clock = Clock()
    with pytest.MonkeyPatch.context() as patch:
        for module in MODULES:
            patch.setattr(module + ".monotonic", clock)
        yield clock
