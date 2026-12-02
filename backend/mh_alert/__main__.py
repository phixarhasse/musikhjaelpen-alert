import argparse
import logging
import socket
import sys
import threading
import webbrowser

import uvicorn

from . import __version__
from .logs import setup_logging
from .paths import data_dir


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":
            # Match uvicorn's reuse behavior for connections still in TIME_WAIT.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mh-alert", description="Musikhjälpen donation alerts")
    parser.add_argument("--host", default="127.0.0.1", help="Address to listen on (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Port (default: 8080)")
    parser.add_argument("--no-browser", action="store_true", help="Don't open the admin page on start")
    parser.add_argument("--debug", action="store_true", help="Verbose logging")
    parser.add_argument(
        "--allow-host", action="append", default=[], metavar="NAME",
        help="Extra hostname the app may be reached by, e.g. mypc.local (localhost and IP addresses always work)",
    )
    args = parser.parse_args(argv)

    data = data_dir()
    setup_logging(data / "logs", logging.DEBUG if args.debug else logging.INFO)
    log = logging.getLogger("main")
    log.info("Musikhjälpen Alert %s – data folder: %s", __version__, data)

    if not _port_free(args.host, args.port):
        log.error("Port %d is already in use. Is mh-alert already running? Try --port %d", args.port, args.port + 1)
        if getattr(sys, "frozen", False) and sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to exit…")
        sys.exit(1)

    from .app import create_app

    if args.host in ("0.0.0.0", "::"):
        log.warning("Listening on all network interfaces: anyone on your network can open the admin page "
                    "(there is no login). Use --host 127.0.0.1 if OBS runs on this computer.")
    app = create_app(data, allowed_hosts=[args.host, *args.allow_host])
    base = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
    log.info("Admin:   %s/admin", base)
    log.info("Overlay: %s/overlay  (add as Browser Source in OBS)", base)
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(f"{base}/admin")).start()

    uvicorn.run(app, host=args.host, port=args.port, log_config=None, ws_ping_interval=20, ws_ping_timeout=20)


if __name__ == "__main__":
    main()
