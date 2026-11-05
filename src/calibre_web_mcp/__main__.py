"""calibre-web-mcp: run the server."""

from __future__ import annotations

import logging
import sys

import uvicorn

from . import config
from .client import CalibreWeb
from .server import build_app
from .service import Library


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    # One line per tool call is ours; the libraries' per-request lines (with
    # URLs and search terms) stay out of the log.
    for noisy in ("httpx", "httpcore", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        settings = config.load()
    except config.ConfigError as exc:
        print(f"calibre-web-mcp: {exc}", file=sys.stderr)
        sys.exit(2)
    calibre = CalibreWeb(settings)
    logging.getLogger("calibre_web_mcp").info("Calibre-Web at %s, %s", settings.url, settings.auth.describe())
    app = build_app(settings.token, calibre, Library(calibre))
    uvicorn.run(app, host=settings.listen_host, port=settings.listen_port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
