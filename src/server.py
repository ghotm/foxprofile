"""Server mode: REST API + web panel, no desktop window. Browsers run hidden.

    python -m src.server [--host 127.0.0.1] [--port 8000]

Exposing it beyond this machine requires FOXPROFILE_API_TOKEN.
"""

import argparse
import os
import pathlib
import sys

# 服务端模式默认走共享 WS 启动器：runner 与守门代理共用同一条 WS 通道。
# 必须在任何 src 模块导入、config 求值之前设置。
os.environ.setdefault("FOXPROFILE_WS_MODE", "1")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> None:
    parser = argparse.ArgumentParser(description="FoxProfile server (API + web panel)")
    parser.add_argument("--host", help="Interface to listen on (default: FOXPROFILE_API_HOST)")
    parser.add_argument("--port", type=int, help="Port (default: FOXPROFILE_API_PORT)")
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Show browser windows instead of running them hidden",
    )
    args = parser.parse_args()

    # Must be decided before src.core.config is imported; runner subprocesses
    # inherit it through the environment. Load .env first so its
    # FOXPROFILE_HEADLESS (e.g. "virtual") wins over the server default.
    from dotenv import load_dotenv

    load_dotenv()
    if args.headed:
        os.environ["FOXPROFILE_HEADLESS"] = "false"
    else:
        os.environ.setdefault("FOXPROFILE_HEADLESS", "true")

    import uvicorn

    from src.api.app import create_app
    from src.api.auth import check_bind_safety
    from src.core import config, migration
    from src.core.about import SUPPORT_URL
    from src.core.container import Container
    from src.core.logging import get_logger

    host = args.host or config.API_HOST
    port = args.port or config.API_PORT
    check_bind_safety(host, config.API_TOKEN)

    logger = get_logger("server")

    # Data on /data outlives the container; prepare it before any service reads
    # it. An incompatible runtime is backed up and stops the start: recreating
    # a profile directory would throw away cookies and fingerprints.
    profiles_file = pathlib.Path(config.PROFILES_FILE)
    try:
        migration.migrate_profiles_file(
            profiles_file,
            profiles_file.with_name(migration.VERSION_FILE_NAME),
        )
    except migration.MigrationError as e:
        # Includes SchemaTooNewError: the data belongs to a newer build and
        # rewriting it would drop fields this build does not know.
        logger.error("Refusing to start: %s", e)
        print(f"FoxProfile cannot start: {e}", file=sys.stderr)
        raise SystemExit(1) from e
    runtime_error = migration.check_runtime_and_backup(
        profiles_file.with_name(migration.RUNTIME_FILE_NAME),
        migration.current_runtime(),
        data_dir=config.DATA_DIR,
        backup_dir=profiles_file.parent / migration.BACKUP_DIR_NAME,
    )
    if runtime_error is not None:
        logger.error("Refusing to start: %s", runtime_error)
        print(f"FoxProfile cannot start: {runtime_error}", file=sys.stderr)
        raise SystemExit(1)
    migration.cleanup_stale()

    container = Container()
    # Load profiles before binding the port: an unreadable profiles.json must
    # stop the start, never leave a server running with an empty registry that
    # would overwrite the user's file on the first change.
    from src.services.profile.manager import ProfileDataError

    try:
        _ = container.profile_manager
    except ProfileDataError as e:
        logger.error("Refusing to start: %s", e)
        print(f"FoxProfile cannot start: {e}", file=sys.stderr)
        raise SystemExit(1) from e
    # 守门代理由 create_app 的 lifespan 启动 / 停止；先在这里建好实例，
    # 保证 launcher 和 API 用的是同一个。
    _ = container.gatekeeper
    app = create_app(container, self_url=f"http://127.0.0.1:{port}")
    logger.info("FoxProfile server on http://%s:%s (panel at /)", host, port)
    print(f"FoxProfile panel: http://{host}:{port}/   API docs: http://{host}:{port}/docs")
    print(f"Like FoxProfile? Support it: {SUPPORT_URL}")
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        container.browser_launcher.shutdown_all()


if __name__ == "__main__":
    main()
