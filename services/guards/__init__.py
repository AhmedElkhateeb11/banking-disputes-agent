"""Guards around the model: what goes in (injection scan) and what comes out (output checks).

GUARDS=off switches both off, only so that red teaming can measure the attack success rate without them
(security/redteam/). Outside development that setting stops the service instead.
"""

import os


def enabled() -> bool:
    if os.getenv("GUARDS", "on") != "off":
        return True
    if os.getenv("BANK_ENV") != "development":
        raise RuntimeError("GUARDS=off is only allowed in development, to measure what the guards stop")
    return False
