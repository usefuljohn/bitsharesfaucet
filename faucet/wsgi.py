"""For a production web server: point it at faucet.wsgi:application and set FAUCET_CONFIG."""

import logging
import os

from .config import load
from .start import build
from .web import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
application = create_app(build(load(os.environ.get("FAUCET_CONFIG", "config.toml"))))
