import json
import re
from dataclasses import dataclass
from pathlib import Path


TOKEN_RE = re.compile(r"[a-z0-9]+")
IGNORED = {"a", "and", "for", "in", "of", "the", "to", "with"}


def tokens(text):
    return {token for token in TOKEN_RE.findall(str(text).lower()) if token not in IGNORED}


@dataclass(frozen=True)
class Match:
    item: dict
    confidence: float
    evidence: list[str]


class GSBPMCatalog:
    def __init__(self, reference_path):
        with Path(reference_path).open(encoding="utf-8") as reference_file:
            document = json.load(reference_file)
        self.phases = document["sections"]["eighth_phases_and_sub_processes"]["phases"]

    @staticmethod
    def _text(item):
        return " ".join(
            str(item.get(key, "")) for key in
            ("phase_name", "sub_process_name", "name", "description", "purpose")
        )

    def search(self, query, items):
        query_tokens = tokens(query)
        ranked = []
        for item in items:
            item_tokens = tokens(self._text(item))
            overlap = query_tokens & item_tokens
            score = len(overlap) / max(1, min(len(query_tokens), len(item_tokens)))
            primary_name = next(
                (
                    item.get(key)
                    for key in ("phase_name", "sub_process_name", "name")
                    if item.get(key)
                ),
                "",
            )
            if tokens(primary_name) and tokens(primary_name) <= query_tokens:
                score = 1.0
            ranked.append((score, len(overlap), item, sorted(overlap)))
        score, _, item, evidence = max(
            ranked, key=lambda candidate: (candidate[0], candidate[1], self._text(candidate[2]))
        )
        return Match(item=item, confidence=round(score, 3), evidence=evidence)

    def phase(self, query):
        return self.search(query, self.phases)

    def subprocess(self, phase, query):
        return self.search(query, phase["sub_processes"])

    def activity(self, subprocess, query):
        return self.search(query, subprocess["activities"])
