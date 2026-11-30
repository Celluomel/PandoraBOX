"""Input-driven affect profile composition helpers.

These helpers preserve the affect channels supplied by the model. They do not
classify language, map words to feelings, or constrain the channel vocabulary.
"""
from __future__ import annotations

import math
import re
from typing import Any


_CHANNEL_ID = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_PROFILE_SCALARS = ("valence", "arousal", "mood_valence", "mood_arousal")


def affect_channel_deviations(profile: Any) -> dict[str, float]:
    """Return finite baseline-relative channel deviations from a snapshot."""
    if not isinstance(profile, dict):
        return {}
    channels = profile.get("channels")
    if not isinstance(channels, dict):
        return {}
    result: dict[str, float] = {}
    for raw_name, item in channels.items():
        name = str(raw_name).casefold()
        if not _CHANNEL_ID.fullmatch(name) or not isinstance(item, dict):
            continue
        try:
            value = float(item["value"])
            baseline = float(item.get("baseline", value))
            deviation = float(item.get("deviation", value - baseline))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if all(math.isfinite(number) for number in (value, baseline, deviation)):
            result[name] = max(-1.0, min(1.0, deviation))
    return result


def affect_profile_change(previous: Any, current: Any) -> float:
    """Measure affect shifts and learned appraisal-pattern changes separately."""
    before = affect_channel_deviations(previous)
    after = affect_channel_deviations(current)
    changes = [abs(after.get(name, 0.0) - before.get(name, 0.0))
               for name in before.keys() | after.keys()]
    before_patterns = previous.get("learned_channels", {}) if isinstance(previous, dict) else {}
    after_patterns = current.get("learned_channels", {}) if isinstance(current, dict) else {}
    if isinstance(before_patterns, dict) and isinstance(after_patterns, dict):
        for pattern_id in before_patterns.keys() | after_patterns.keys():
            old = before_patterns.get(pattern_id, {})
            new = after_patterns.get(pattern_id, {})
            if not isinstance(old, dict):
                old = {}
            if not isinstance(new, dict):
                new = {}
            for key in ("pattern_strength",):
                try:
                    left = float(old.get(key, 0.0))
                    right = float(new.get(key, 0.0))
                    if math.isfinite(left) and math.isfinite(right):
                        changes.append(abs(right - left))
                except (TypeError, ValueError, OverflowError):
                    continue
            old_dimensions = old.get("dimensions", {})
            new_dimensions = new.get("dimensions", {})
            if isinstance(old_dimensions, dict) and isinstance(new_dimensions, dict):
                for dimension in old_dimensions.keys() | new_dimensions.keys():
                    try:
                        left = float(old_dimensions.get(dimension, 0.0))
                        right = float(new_dimensions.get(dimension, 0.0))
                        if math.isfinite(left) and math.isfinite(right):
                            changes.append(abs(right - left))
                    except (TypeError, ValueError, OverflowError):
                        continue
    for name in _PROFILE_SCALARS:
        try:
            old = float(previous.get(name)) if isinstance(previous, dict) else math.nan
            new = float(current.get(name)) if isinstance(current, dict) else math.nan
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(old) and math.isfinite(new):
            changes.append(abs(new - old))
    return max(changes, default=0.0)


def describe_affect_configuration(profile: Any, *, limit: int = 6) -> str:
    """Describe a changing affect mixture from the data's own channel names."""
    if not isinstance(profile, dict):
        return "affect configuration unavailable"
    deviations = affect_channel_deviations(profile)
    salient = sorted(
        ((abs(delta), name, delta) for name, delta in deviations.items()
         if abs(delta) >= 0.015),
        reverse=True,
    )[:max(1, min(8, int(limit)))]
    if salient:
        mixture = "; ".join(f"{name} {delta:+.2f} from baseline"
                             for _, name, delta in salient)
    elif deviations:
        mixture = "channel levels are close to their baselines"
    else:
        mixture = "no channel deviations are recorded"

    projections = []
    for name in _PROFILE_SCALARS:
        try:
            value = float(profile[name])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(value):
            projections.append(f"{name}={value:+.2f}" if "valence" in name
                               else f"{name}={value:.2f}")
    suffix = f"; {', '.join(projections)}" if projections else ""
    patterns = profile.get("learned_channels", {})
    pattern_text = []
    if isinstance(patterns, dict):
        for pattern_id, item in list(patterns.items())[:3]:
            if not isinstance(item, dict) or item.get("status") != "consolidated":
                continue
            try:
                strength = float(item.get("pattern_strength", 0.0))
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(strength):
                continue
            dims = item.get("dimensions", {})
            if isinstance(dims, dict):
                dimensions = ", ".join(
                    f"{str(name)[:32]}={float(value):+.2f}"
                    for name, value in list(dims.items())[:4]
                    if isinstance(value, (int, float)) and math.isfinite(float(value))
                )
            else:
                dimensions = ""
            pattern_text.append(
                f"{str(pattern_id)[:48]} recurrence-match={strength:.2f}"
                + (f" [{dimensions}]" if dimensions else "")
            )
    pattern_suffix = (
        "; recurring appraisal patterns (match score, not emotion intensity): "
        + "; ".join(pattern_text)
        if pattern_text else ""
    )
    return f"affect configuration: {mixture}{suffix}{pattern_suffix}"
