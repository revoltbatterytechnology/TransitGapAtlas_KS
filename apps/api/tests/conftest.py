"""Pytest defaults: avoid live ArcGIS/Census calls during CI and local tests."""

from __future__ import annotations

import os

os.environ.setdefault("INGEST_AUDIT_EXTERNAL", "false")
os.environ.setdefault("PIPELINE_ENABLED", "false")
os.environ.setdefault("PIPELINE_DETAIL_LOG", "false")
