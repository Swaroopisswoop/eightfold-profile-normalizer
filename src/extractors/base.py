"""
Abstract base for all source extractors.

Contract: extract(source_path) returns one dict per candidate found in the
file. Resume sources always return a single-element list. ATS exports may
return many. Each dict maps canonical field names to a list of RawFieldValues
so the merge step has full provenance without knowing anything about sources.
"""

from abc import ABC, abstractmethod

from src.schema import RawFieldValue


class BaseExtractor(ABC):
    SOURCE_ID: str = ""  # stable identifier; set on every concrete subclass

    @abstractmethod
    def extract(self, source_path: str) -> list[dict[str, list[RawFieldValue]]]:
        """Parse source_path; return one canonical field-map per candidate."""
        ...
