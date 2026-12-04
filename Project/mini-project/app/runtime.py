"""Psycopg-compatible event loop on Windows and other supported platforms."""

import asyncio


def loop_factory() -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop()
