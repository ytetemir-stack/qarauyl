"""The checks. Each looks at one thing and returns findings; none of them sends anything."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import Config
from ..core import Finding, Notice
from ..texts import Texts


@dataclass
class Context:
    """What every check gets, and where it puts what it found."""

    config: Config
    texts: Texts
    state: dict[str, Any]
    now: float  # when the round began
    clock: Callable[[], float] = time.time
    findings: list[Finding] = field(default_factory=list)
    notices: list[Notice] = field(default_factory=list)
    inspected: dict[str, dict[str, Any]] = field(default_factory=dict)  # container name -> docker inspect
    secrets: set[str] = field(default_factory=set)
