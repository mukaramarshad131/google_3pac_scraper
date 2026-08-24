"""Flask application entry point for Google Local Pack Analyzer."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _ensure_project_venv() -> None:
    """
    Prefer the project .venv so `python app.py` works even when the shell
    is using system Python (common cause of: No module named 'playwright').
    """
    if os.environ.get("GLPA_SKIP_VENV_REEXEC") == "1":
        return

    base = Path(__file__).resolve().parent
    if sys.platform == "win32":
        venv_python = base / ".venv" / "Scripts" / "python.exe"
    else:
        venv_python = base / ".venv" / "bin" / "python"

    if not venv_python.exists():
        return

    try:
        current = Path(sys.executable).resolve()
        target = venv_python.resolve()
    except OSError:
        return

    if current == target:
        return

    os.environ["GLPA_SKIP_VENV_REEXEC"] = "1"
    os.execv(str(target), [str(target), *sys.argv])


_ensure_project_venv()

from flask import Flask

from config import Config
from routes.api_routes import api_bp
from routes.download_routes import download_bp
from routes.processing_routes import processing_bp
from routes.upload_routes import upload_bp
from services.container import build_container
from services.logging_service import LoggingService, get_logger


def _check_playwright() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        print(
            "ERROR: Playwright is not installed in this Python environment.\n"
            f"  Python: {sys.executable}\n"
            "  Fix:  .\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt\n"
            "        .\\.venv\\Scripts\\python.exe -m playwright install chromium\n"
            "  Then run:  .\\.venv\\Scripts\\python.exe app.py",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


def create_app(config_object: type[Config] = Config) -> Flask:
    """Application factory with layered service injection."""
    Config.ensure_directories()
    LoggingService.configure()

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["SECRET_KEY"] = config_object.SECRET_KEY
    app.config["MAX_CONTENT_LENGTH"] = config_object.MAX_CONTENT_LENGTH
    app.config["UPLOAD_FOLDER"] = str(config_object.UPLOAD_FOLDER)

    container = build_container()
    app.extensions["container"] = container

    app.register_blueprint(upload_bp)
    app.register_blueprint(processing_bp)
    app.register_blueprint(download_bp)
    app.register_blueprint(api_bp)

    logger = get_logger("app")
    logger.info("Google Local Pack Analyzer application created.")
    logger.info("Using Python: %s", sys.executable)

    @app.context_processor
    def inject_globals():
        return {
            "app_name": "Google Local Pack Analyzer",
            "app_version": "1.0.0",
        }

    return app


app = create_app()


if __name__ == "__main__":
    import subprocess
    import threading
    import webbrowser

    _check_playwright()

    # Stop leftover servers from earlier runs (common cause of localhost hanging).
    cleanup = Config.BASE_DIR / "scripts" / "kill_stale_server.py"
    if cleanup.exists():
        subprocess.run(
            [sys.executable, str(cleanup)],
            check=False,
            env={**os.environ, "PORT": str(Config.PORT)},
        )

    get_logger("app").info(
        "Starting server on %s:%s (debug=%s)",
        Config.HOST,
        Config.PORT,
        Config.DEBUG,
    )

    def _open_browser() -> None:
        host = Config.HOST
        if host in {"0.0.0.0", "::"}:
            host = "127.0.0.1"
        url = f"http://{host}:{Config.PORT}/"
        get_logger("app").info("Opening browser at %s", url)
        webbrowser.open(url)

    if Config.OPEN_BROWSER:
        threading.Timer(1.5, _open_browser).start()

    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG, threaded=True)
