"""PySide6 desktop interface for drive_search.

This is the only part of the project that imports PySide6. The UI is a thin layer
over the framework-independent search engine: widgets collect input, hand a plain
``SearchRequest`` to :class:`~drive_search.gui.viewmodel.SearchViewModel`, and
render the returned :class:`~drive_search.models.Match` data. Keeping this package
isolated preserves the dependency direction ``gui -> main/models`` and lets the
engine and viewmodel stay Qt-free and testable.

Note: this ``__init__`` deliberately imports nothing, so importing the (Qt-free)
``viewmodel`` module never pulls in PySide6.
"""
from __future__ import annotations

__all__: list[str] = []
