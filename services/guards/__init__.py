"""Guards around the model: what goes in (injection scan) and what comes out (output checks).

GUARDS=off switches both off, only so that red teaming can measure the attack success rate without them
(security/redteam/). GUARD_CLASSIFIER=off keeps only the rules, for unit tests.
Outside development either setting stops the service instead.
"""

import os


def _on(name: str) -> bool:
    if os.getenv(name, "on") != "off":
        return True
    if os.getenv("BANK_ENV") != "development":
        raise RuntimeError(f"{name}=off is only allowed in development, to test or to measure the guards")
    return False


def enabled() -> bool:
    return _on("GUARDS")


def classifier_on() -> bool:
    return _on("GUARD_CLASSIFIER")
