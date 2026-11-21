"""One place to configure logging, so every command logs the same way."""

import logging


def configure_logging(level: str) -> None:
    """Log to the terminal (stderr). Docker collects it from there.

    Never log the Garmin API key, a bearer token, GPS coordinates or other personal details.
    """
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        force=True,  # replace any handlers a library installed earlier
    )
