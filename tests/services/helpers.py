"""Type aliases for the service-test fixtures in conftest.py (importable, unlike conftest)."""

from collections.abc import Callable

NewUser = Callable[[str], str]
NewEvent = Callable[[str], str]
AddGuest = Callable[[str, str], None]
Party = dict[str, str]  # {"george": id, "dana": id, "alex": id, "event": id}
