import sys

from loguru import logger

DEFAULT_LOG_LEVEL = "INFO"

# loguru's built-in handler writes to stderr, which Jupyter renders as red
# output, and its default format prepends a timestamp and module:function:line.
LOG_FORMAT = "[AMARES | {level}] {message}"

# id of the handler this module owns, so repeated calls replace it instead of
# dropping handlers the host application installed.
_handler_id = None

# The level that the user has chosen, or None
_user_level = None


def _skip_batch_info(record):
    # BATCH_INFO belongs in the rotating log file that
    # run_parallel_fitting_with_progress opens, not on the console.
    return record["level"].name != "BATCH_INFO"


def set_log_level(level=None):
    """
    Set the console log level for pyAMARES.

    On import, pyAMARES replaces loguru's default handler, which shows every
    message down to DEBUG, with one that writes ``level`` and above to stdout.
    Only that default handler is removed, so a handler installed by an
    application embedding pyAMARES keeps working.

    Args:
        level (str, optional): The lowest level to show. One of "TRACE", "DEBUG",
          "INFO", "SUCCESS", "WARNING", "ERROR" or "CRITICAL", case-insensitive.
          Defaults to "INFO". The worker processes of ``run_parallel_fitting_with_progress``
          use the same level, but "WARNING" by default (new in 0.3.40).

    Examples:
        >>> from pyAMARES.libs.logger import set_log_level
        >>> set_log_level("debug")  # show the per-fit diagnostics
    """
    global _handler_id, _user_level

    if _handler_id is None:
        try:
            logger.remove(0)  # loguru's default stderr handler
        except ValueError:
            pass  # the application removed it before importing pyAMARES
    else:
        logger.remove(_handler_id)

    _handler_id = logger.add(
        sys.stdout,
        level=(level or DEFAULT_LOG_LEVEL).upper(),
        format=LOG_FORMAT,
        filter=_skip_batch_info,
    )
    _user_level = level


def set_worker_log_level(level):
    """
    Set the console log level in a worker process, which can start with the default level of a new import.

    Args:
        level (str or None): The level chosen by the user in the main process. None means "WARNING", because the
          messages of each fit would be repeated for every FID of a batch.
    """
    try:
        set_log_level(level or "WARNING")
    except ValueError:
        pass  # The application has removed the handler of pyAMARES, so nothing is shown
