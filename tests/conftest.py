import os
import sys
from pathlib import Path

# Make the project root importable no matter where pytest is invoked from.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tests never touch the network (MockTransport / fake clients only). Some
# environments export proxy variables -- notably no_proxy values containing
# IPv6 literals -- that httpx's URL parser rejects while merely
# *constructing* a client, so strip them before httpx-backed modules load.
for _var in (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
):
    os.environ.pop(_var, None)
