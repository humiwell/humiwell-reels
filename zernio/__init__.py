"""Zernio (zernio.com): the posting service the TikTok and X robots share. See zernio/client.py."""
from .client import (BASE, Zernio, ZernioError, key_from_env, platform_entry, post_id,  # noqa: F401
                     tiktok_entry)
