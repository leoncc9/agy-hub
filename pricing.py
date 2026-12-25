"""Time-series official model pricing and model normalization utilities."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PriceRate:
    input_per_1m: float
    output_per_1m: float
    cache_read_per_1m: float


# Time-series official pricing (USD per 1M tokens).
# Each family has a list of effective-from rules sorted ascending by effective_from ISO UTC timestamp.
DEFAULT_PRICING_RULES: dict[str, dict[str, Any]] = {
    "gemini-4-hydrogen": {
        "display_name": "Gemini 4 Hydrogen",
        "pool_group": "gemini",
        "show_in_capacity_table": True,
        "order": 1,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 1.50,
                "output_per_1m": 7.50,
                "cache_read_per_1m": 0.075,
            }
        ],
    },
    "gemini-helium": {
        "display_name": "Gemini Helium",
        "pool_group": "gemini",
        "show_in_capacity_table": True,
        "order": 2,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 1.50,
                "output_per_1m": 7.50,
                "cache_read_per_1m": 0.075,
            }
        ],
    },
    "gemini-4-neon": {
        "display_name": "Gemini 4 Neon",
        "pool_group": "gemini",
        "show_in_capacity_table": True,
        "order": 3,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 3.00,
                "output_per_1m": 15.00,
                "cache_read_per_1m": 0.15,
            }
        ],
    },
    "gemini-4-carbon": {
        "display_name": "Gemini 4 Carbon",
        "pool_group": "gemini",
        "show_in_capacity_table": True,
        "order": 4,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 2.00,
                "output_per_1m": 10.00,
                "cache_read_per_1m": 0.10,
            },
            {
                "effective_from": "2026-12-01T00:00:00Z",
                "input_per_1m": 4.00,
                "output_per_1m": 20.00,
                "cache_read_per_1m": 0.20,
            },
        ],
    },
    "gemini-4-argon": {
        "display_name": "Gemini 4 Argon",
        "pool_group": "gemini",
        "show_in_capacity_table": False,
        "order": 5,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 2.00,
                "output_per_1m": 10.00,
                "cache_read_per_1m": 0.10,
            },
            {
                "effective_from": "2026-12-01T00:00:00Z",
                "input_per_1m": 4.00,
                "output_per_1m": 20.00,
                "cache_read_per_1m": 0.20,
            },
        ],
    },
    "claude-sonnet-5-5": {
        "display_name": "Claude Sonnet 5.5",
        "pool_group": "3p",
        "show_in_capacity_table": True,
        "order": 10,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 2.00,
                "output_per_1m": 10.00,
                "cache_read_per_1m": 0.10,
            }
        ],
    },
    "claude-opus-5-5": {
        "display_name": "Claude Opus 5.5",
        "pool_group": "3p",
        "show_in_capacity_table": True,
        "order": 11,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 4.00,
                "output_per_1m": 20.00,
                "cache_read_per_1m": 0.20,
            }
        ],
    },
    "claude-fable-5-2": {
        "display_name": "Claude Fable 5.2",
        "pool_group": "3p",
        "show_in_capacity_table": True,
        "order": 12,
        "tiers": [
            {
                "effective_from": "2020-01-01T00:00:00Z",
                "input_per_1m": 8.00,
                "output_per_1m": 40.00,
                "cache_read_per_1m": 0.20,
            }
        ],
    },
}


def normalize_model_family(raw_model: str | None) -> tuple[str, str]:
    """Map raw Antigravity model slug to (model_family, pool_group)."""
    m = (raw_model or "").strip().lower()
    if not m:
        return ("gemini-4-neon", "gemini")

    if "fable" in m:
        return ("claude-fable-5-2", "3p")
    if "claude-opus" in m or "opus" in m:
        return ("claude-opus-5-5", "3p")
    if "claude-sonnet" in m or "sonnet" in m or "claude" in m:
        return ("claude-sonnet-5-5", "3p")
    if "gpt" in m or "o1" in m or "o3" in m:
        return ("claude-sonnet-5-5", "3p")

    if "helium" in m:
        return ("gemini-helium", "gemini")
    if "hydrogen" in m or "flash" in m:
        return ("gemini-4-hydrogen", "gemini")
    if "neon" in m:
        return ("gemini-4-neon", "gemini")
    if "argon" in m:
        return ("gemini-4-argon", "gemini")
    if "carbon" in m or "g1-pro" in m or "orchestrator" in m:
        return ("gemini-4-carbon", "gemini")
    return ("gemini-4-neon", "gemini")


def get_rate_for_timestamp(
    family: str,
    ts_iso: str,
    pricing_rules: dict[str, dict[str, Any]] | None = None,
) -> PriceRate:
    """Resolve effective rate for a model family at a given UTC ISO timestamp."""
    rules = pricing_rules or DEFAULT_PRICING_RULES
    entry = rules.get(family) or rules.get("gemini-4-neon") or DEFAULT_PRICING_RULES["gemini-4-neon"]
    tiers = entry.get("tiers") or []
    if not tiers:
        return PriceRate(3.00, 15.00, 0.15)

    chosen = tiers[0]
    if len(tiers) > 1:
        for tier in sorted(tiers, key=lambda x: x.get("effective_from", "")):
            if ts_iso >= tier.get("effective_from", ""):
                chosen = tier
            else:
                break
    return PriceRate(
        input_per_1m=float(chosen["input_per_1m"]),
        output_per_1m=float(chosen["output_per_1m"]),
        cache_read_per_1m=float(chosen["cache_read_per_1m"]),
    )


def merge_default_pricing_rules(
    stored_rules: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Merge newly added built-in model families into stored pricing_rules without clobbering user edits.

    Returns `(merged_rules, added_family_keys)`.
    """
    if not isinstance(stored_rules, dict) or not stored_rules:
        return copy.deepcopy(DEFAULT_PRICING_RULES), list(DEFAULT_PRICING_RULES.keys())

    merged = copy.deepcopy(stored_rules)
    added: list[str] = []
    for fam_key, fam_def in DEFAULT_PRICING_RULES.items():
        if fam_key not in merged:
            merged[fam_key] = copy.deepcopy(fam_def)
            added.append(fam_key)

    # When migrating a pre-Helium DB (where hydrogen=1, neon=2, carbon=3, argon=4),
    # shift untouched legacy orders so Gemini Helium sits cleanly between Hydrogen and Neon.
    if "gemini-helium" in added:
        legacy_shifts = (
            ("gemini-4-neon", 2, 3),
            ("gemini-4-carbon", 3, 4),
            ("gemini-4-argon", 4, 5),
        )
        for fam_key, old_ord, new_ord in legacy_shifts:
            entry = merged.get(fam_key)
            if isinstance(entry, dict) and entry.get("order") == old_ord:
                entry["order"] = new_ord

    return merged, added


def compute_turn_cost_usd(
    raw_model: str | None,
    ts_iso: str,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    pricing_rules: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str, float]:
    """Compute (model_family, pool_group, cost_usd) for a single model turn."""
    family, pool_group = normalize_model_family(raw_model)
    rate = get_rate_for_timestamp(family, ts_iso, pricing_rules)
    cost = (
        max(0, input_tokens) * rate.input_per_1m
        + max(0, output_tokens) * rate.output_per_1m
        + max(0, cache_read_tokens) * rate.cache_read_per_1m
    ) / 1_000_000.0
    return family, pool_group, cost
