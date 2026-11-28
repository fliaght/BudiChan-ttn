"""python -m app  -- start the service with the host / port from config.yaml."""
import os

import uvicorn

from .config import load_settings
from .main import create_app

settings = load_settings()
uvicorn.run(
    create_app(settings),
    host=settings.host,
    port=settings.port,
    proxy_headers=True,  # read X-Forwarded-Proto from Cloudflare Tunnel, so links use https
    forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    log_level=settings.log_level.lower(),
)
