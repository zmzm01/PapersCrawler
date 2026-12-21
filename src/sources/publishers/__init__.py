"""Shared publisher access and publisher-specific article parsers."""

import logging

# Keep the existing log channel across all publisher modules.
logger = logging.getLogger("sources.publisher")
