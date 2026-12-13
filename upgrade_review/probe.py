"""Fixed, offline constructor checks. This program never imports code from a review."""
import asyncio
import json
import platform
import sys
import warnings
from importlib import metadata

def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise RuntimeError("Network disabled during probe")

# Windows creates a loopback socket pair for the event loop itself.
loop = asyncio.new_event_loop()
sys.addaudithook(offline)

import httpx
from openai import AsyncOpenAI, OpenAI

def attempt(fn):
    try:
        fn()
    except TypeError as e:
        if "unexpected keyword argument 'proxies'" not in str(e):
            raise
        return str(e)
    return "ok"

async def check_async():
    async with AsyncOpenAI(api_key="offline-fixture"):
        pass

def check_sync():
    with OpenAI(api_key="offline-fixture"):
        pass

def custom():
    with httpx.Client(trust_env=False) as client:
        OpenAI(api_key="offline-fixture", http_client=client).close()

def direct():
    with httpx.Client(proxies=None, trust_env=False):
        pass

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    results = {"python": platform.python_version(),
               "openai": metadata.version("openai"), "httpx": metadata.version("httpx"),
               "sync": attempt(check_sync), "async": attempt(lambda: loop.run_until_complete(check_async())),
               "custom": attempt(custom), "direct": attempt(direct)}
    loop.close()
    print(json.dumps(results))
