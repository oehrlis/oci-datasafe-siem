"""Process entry point: ``python -m dsiem_forwarder``.

Exit codes: 0 orderly shutdown, 1 unhandled error, 2 configuration or start-up
error, 3 HEC refuses delivery (token rejected, or a whole batch or a series of
records rejected; the position is not moved), 4 state write conflict.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping
from typing import IO

from .cloud import ApiError, CloudServices
from .forwarder import Forwarder, StartupError
from .hec import HecAuthError, HecClient, HecRejectSeries
from .jsonlog import LOGGER_NAME, LogShipper, attach_shipper, setup_logging
from .settings import ConfigError, Settings, check_hec_url, load_settings, log_level_from
from .state import StateConflict
from .timefmt import Clock, StopSignal

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_HEC_AUTH = 3
EXIT_HEC_REJECTED = 3  # same operator action as a rejected token: the HEC side needs a fix
EXIT_STATE_CONFLICT = 4

log = logging.getLogger("dsiem.main")

CloudFactory = Callable[[Settings], CloudServices]


def _default_cloud(settings: Settings) -> CloudServices:
    from .ocicloud import build_cloud

    return build_cloud(settings)


def install_signal_handlers(stop: StopSignal) -> None:
    def handler(signum: int, _frame: object) -> None:
        log.info("signal received, stopping", extra={"signal": signal.Signals(signum).name})
        stop.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def resolve_hec(settings: Settings, cloud: CloudServices) -> tuple[str, str]:
    """HEC base URL and token from Vault secrets, or plain values for local runs."""
    if (settings.hec_url_secret or settings.hec_token_secret) and cloud.secrets is None:
        raise StartupError("secret OCIDs configured but no secrets client available")
    try:
        url = cloud.secrets.read(settings.hec_url_secret) if settings.hec_url_secret and cloud.secrets else None
        token = cloud.secrets.read(settings.hec_token_secret) if settings.hec_token_secret and cloud.secrets else None
    except ApiError as exc:
        raise StartupError(f"cannot resolve HEC secret: {exc}") from exc
    url = url or settings.hec_url
    token = token or settings.hec_token
    if not url or not token:
        raise StartupError("HEC URL or token is empty")
    if settings.hec_url_secret:
        problem = check_hec_url(url, settings.hec_tls_verify)
        if problem:
            raise StartupError(f"HEC URL from the secret {problem}")
    if not settings.hec_token_secret:
        log.warning("HEC token taken from a plain environment variable; use DSIEM_HEC_TOKEN_SECRET_OCID in production")
    if not settings.hec_tls_verify:
        log.warning("HEC certificate verification is disabled (DSIEM_HEC_TLS_VERIFY=false)")
    return url, token


def main(
    env: Mapping[str, str] | None = None,
    cloud_factory: CloudFactory | None = None,
    stream: IO[str] | None = None,
    stop: StopSignal | None = None,
    clock: Clock | None = None,
    handle_signals: bool = True,
) -> int:
    env = os.environ if env is None else env
    worker = (env.get("DSIEM_WORKER_NAME") or "worker-01").strip() or "worker-01"
    formatter = setup_logging(worker, log_level_from(env), stream)
    formatter.add_secret(env.get("DSIEM_HEC_TOKEN", "").strip())

    try:
        settings = load_settings(env)
    except ConfigError as exc:
        log.error("configuration invalid", extra={"problems": exc.problems})
        return EXIT_CONFIG
    logging.getLogger(LOGGER_NAME).setLevel(settings.log_level)

    stop = stop or StopSignal()
    if handle_signals:
        install_signal_handlers(stop)
    shipper: LogShipper | None = None
    try:
        cloud = (cloud_factory or _default_cloud)(settings)
        log.info("OCI authentication", extra={"auth": cloud.auth_method})
        if settings.log_ocid and cloud.logs is not None:
            logs_api, log_id = cloud.logs, settings.log_ocid
            shipper = LogShipper(lambda lines: logs_api.put(log_id, settings.worker_name, lines), settings.worker_name)
            attach_shipper(shipper, formatter)
            shipper.start()
        url, token = resolve_hec(settings, cloud)
        formatter.add_secret(token)
        verify: bool | str = settings.hec_ca_file or settings.hec_tls_verify
        hec = HecClient(url, token, settings.hec_timeout_sec, verify)
        forwarder = Forwarder(settings, cloud, hec, clock=clock, stop=stop, shipper=shipper)
        forwarder.start()
        forwarder.run()
        return EXIT_OK
    except (StartupError, ApiError) as exc:
        log.error("start-up failed", extra={"error": str(exc)})
        return EXIT_CONFIG
    except HecAuthError as exc:
        log.error("HEC rejected the token; stopping", extra={"error": str(exc)})
        return EXIT_HEC_AUTH
    except HecRejectSeries as exc:
        log.error(
            "HEC rejects a series of records (index, endpoint or HEC configuration); stopping without moving the "
            "position",
            extra={"error": str(exc)},
        )
        return EXIT_HEC_REJECTED
    except StateConflict as exc:
        log.error("state write conflict; another instance owns this state object", extra={"error": str(exc)})
        return EXIT_STATE_CONFLICT
    except Exception:
        log.exception("unhandled error")
        return EXIT_ERROR
    finally:
        if shipper is not None:
            shipper.flush_and_stop(5.0)


if __name__ == "__main__":
    sys.exit(main())
