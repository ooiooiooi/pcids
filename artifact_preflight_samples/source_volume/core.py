"""Entry and reusable validators for the generated source corpus."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping


_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")
_DIGEST = re.compile(r"[0-9a-fA-F]+\Z")


@dataclass(frozen=True, slots=True)
class Criterion:
    field: str
    operation: str
    low: int = 0
    high: int = 0
    choices: tuple[str, ...] = ()
    required: bool = True

    def inspect(self, document: Mapping[str, object]) -> str | None:
        if self.field not in document:
            return "required" if self.required else None
        value = document[self.field]
        expected = self.operation
        if expected == "integer_range":
            return None if type(value) is int and self.low <= value <= self.high else "integer_range"
        if expected == "aligned_integer":
            valid = type(value) is int and value >= self.low and value % self.high == 0
            return None if valid else "aligned_integer"
        if expected == "one_of":
            return None if isinstance(value, str) and value in self.choices else "unknown_choice"
        if expected == "flag":
            return None if type(value) is bool else "boolean_required"
        if not isinstance(value, str):
            return "text_required"
        if expected == "text_length":
            return None if self.low <= len(value) <= self.high else "text_length"
        if expected == "identifier":
            valid = self.low <= len(value) <= self.high and _IDENTIFIER.fullmatch(value)
            return None if valid else "invalid_identifier"
        if expected == "hex_digest":
            valid = len(value) == self.low and _DIGEST.fullmatch(value)
            return None if valid else "invalid_digest"
        raise ValueError(f"Unknown source corpus operation {expected}")

    def example_value(self) -> object:
        if self.operation == "integer_range":
            return self.low
        if self.operation == "aligned_integer":
            return ((self.low + self.high - 1) // self.high) * self.high
        if self.operation == "one_of":
            return self.choices[0]
        if self.operation == "flag":
            return True
        if self.operation == "hex_digest":
            return "a" * self.low
        if self.operation in {"identifier", "text_length"}:
            return "x" * self.low
        raise ValueError(f"Unknown source corpus operation {self.operation}")


class RuleProfile:
    identifier: str
    module_code: str
    label: str
    validations: tuple[Criterion, ...]

    @classmethod
    def evaluate(cls, document: Mapping[str, object]) -> dict:
        findings = []
        for rule in cls.validations:
            issue = rule.inspect(document)
            if issue is not None:
                findings.append({"field": rule.field, "issue": issue})
        return {
            "profile": cls.identifier,
            "module": cls.module_code,
            "evaluated": len(cls.validations),
            "accepted": not findings,
            "findings": findings,
        }

    @classmethod
    def example(cls) -> dict:
        return {rule.field: rule.example_value() for rule in cls.validations if rule.required}


def get_profile(name: str) -> type[RuleProfile]:
    from .generated.registry import PROFILES_BY_NAME

    try:
        return PROFILES_BY_NAME[name.strip().upper()]
    except KeyError as exc:
        raise ValueError(f"Unknown source corpus profile {name}") from exc


def describe_corpus() -> dict:
    from .generated.registry import PROFILES_BY_NAME

    groups = {}
    for profile in PROFILES_BY_NAME.values():
        module = groups.setdefault(profile.module_code, {"label": profile.label, "profiles": 0, "criteria": 0})
        module["profiles"] += 1
        module["criteria"] += len(profile.validations)
    return {"profiles": len(PROFILES_BY_NAME), "modules": groups}
