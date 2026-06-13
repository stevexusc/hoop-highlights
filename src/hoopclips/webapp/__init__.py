"""Local single-user web UI over the hoopclips pipeline.

A thin stdlib ``http.server`` backend (no third-party runtime deps — same ethos as the
rest of hoopclips) serving ONE page. It orchestrates the existing pipeline library
functions (``pipeline.detect/cut/players_scan/confirm/assemble``) and serves the
roster thumbnails and cut clips straight off the workdir, exactly as ``review.html``
does — the filesystem stays the UI, the browser is just a nicer lens over it.

Entry point: ``serve(workdir, host, port, open_browser)`` (wired to ``hoopclips serve``).
"""
from hoopclips.webapp.server import serve

__all__ = ["serve"]
