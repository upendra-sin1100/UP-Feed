"""Global isolation guards imported before application modules in tests."""
import os
from unittest.mock import patch

import httpx
import requests


for _name in tuple(os.environ):
    if _name.startswith("SUPABASE_"):
        os.environ.pop(_name, None)

# Application modules load backend/.env at import time; tests must not load credentials.
patch("dotenv.load_dotenv", return_value=False).start()


def _blocked_network(*_args, **_kwargs):
    raise AssertionError("Unexpected live network call during tests")


patch.object(requests.sessions.Session, "request", _blocked_network).start()
patch.object(httpx.Client, "send", _blocked_network).start()
patch.object(httpx.AsyncClient, "send", _blocked_network).start()
