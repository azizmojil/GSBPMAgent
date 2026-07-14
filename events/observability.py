import logging
import time
from contextlib import contextmanager


logger = logging.getLogger("gsbpm.swarm")


@contextmanager
def observe(node, correlation_id):
    started = time.monotonic()
    try:
        yield
    except Exception:
        logger.exception("node_failed node=%s correlation_id=%s", node, correlation_id)
        raise
    finally:
        logger.info(
            "node_complete node=%s correlation_id=%s duration_ms=%d",
            node, correlation_id, int((time.monotonic() - started) * 1000),
        )
