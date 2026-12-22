"""Domain configuration: one YAML file per area of law."""

from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]
CODES_FILE = ROOT / "configs" / "codes.yaml"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in the YAML is an error, not a no-op


class Traversal(Strict):
    max_depth: int = Field(3, ge=0)
    beam_k: int = Field(4, ge=1)
    min_score: float = 0.35
    follow: list[Literal["CITES", "CITED_BY", "SEMANTIC"]] = ["CITES", "CITED_BY"]


class DomainConfig(Strict):
    domain: str
    reference_date: date
    # The corpus always holds every text. These are only the codes looked at first when an
    # article number is given without its code.
    main_codes: list[str] = Field(min_length=1)
    issue_taxonomy: list[str] = Field(min_length=1)
    reference_patterns: str = "default_fr"
    traversal: Traversal = Traversal()
    llm_prompts: Path
    eval_set: Path

    def code_ids(self, codes_file: Path = CODES_FILE) -> dict[str, str]:
        """Map each main code name to its LEGITEXT ID."""
        known = yaml.safe_load(codes_file.read_text(encoding="utf-8"))
        if missing := [c for c in self.main_codes if c not in known]:
            raise ValueError(f"No LEGITEXT ID in {codes_file} for: {', '.join(missing)}")
        return {c: known[c] for c in self.main_codes}


def load_domain(path: Path) -> DomainConfig:
    return DomainConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
