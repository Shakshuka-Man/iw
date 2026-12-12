"""Convenience constructors for the trigger payloads that are a trap to write by hand.

`iw.iw` is a 1-1 reconstruction of the Infinite Worlds objects, and nothing more -- the engine has no
helpers, so neither does it. This module is where the conveniences live instead, kept out of the model on
purpose. The basic tutorials build triggers from the raw `iw` objects; the advanced tutorials reach for
this once doing it by hand stops scaling.

Reading and writing a tracked item are the two things triggers overwhelmingly do, and the engine's payload
for both is a trap: it carries the item's id *inside* `data`, next to the `trackedItemID` field that also
carries it. Write it by hand and you write the id twice, and nothing checks that the two agree. Get it
wrong and the world loads perfectly and the trigger silently never fires.

These take the item itself, so the id is written once, by us.

Changing specialist instructions is the other trap: the engine wants every instruction set's override
flag, including the ones the effect leaves alone, and its editor discards an effect that lacks one.
"""

from dataclasses import asdict

from .iw import (
    ConditionType,
    EffectType,
    Inequality,
    TextComparison,
    TrackedItem,
    TrackedItemAction,
    TriggerCondition,
    TriggerEffect,
    VideoPromptInstructions,
)


def _id_of(item: "TrackedItem | str") -> str:
    """An item, or a raw id -- `turn_number` and friends are engine built-ins with no TrackedItem."""
    return item if isinstance(item, str) else item.id


def set_tracked_item(
    item: "TrackedItem | str",
    value: str,
    action: TrackedItemAction = TrackedItemAction.SET,
    replace_with: str = "",
) -> TriggerEffect:
    """An effect that writes a tracked item: set it, or add to / subtract from it. On a text item, ADD
    appends -- with nothing in between, so include any line break yourself -- and SUBTRACT removes the
    text if present. With REPLACE, `value` is the text to find and `replace_with` what to swap in.

    Schema 2.4 adds four keys for writing into part of a structured item. They are written at the values
    the engine's own export gives a write to the whole item."""
    item_id = _id_of(item)
    return TriggerEffect(
        type=EffectType.SET_TRACKED_ITEM_VALUE,
        trackedItemID=item_id,
        data={
            "action": action,
            "newValue": value,
            "replaceWith": replace_with,
            "trackedItemID": item_id,
            "path": "",
            "updateMode": "path",
            "listExpression": "",
            "targetExpression": "",
        },
    )


def tracked_item_is(
    item: "TrackedItem | str",
    value: str,
    inequality: Inequality = Inequality.IS_EXACTLY,
    text_comparison: TextComparison = TextComparison.CONTAINS,
) -> TriggerCondition:
    """A condition that reads a tracked item: fire while it is exactly / at least / at most `value`, or
    for a text item, while it does or does not contain it.

    Two things match the engine's own export (schema 2.4). The inequality is written into `data` always,
    and *also* alongside it -- but only when it is not `IS_EXACTLY`, the default it does not write down.
    And `textComparison` is always written: the engine puts it on every tracked-item condition, text or
    number. Text items in fact have no exact match -- only `contains` / `does_not_contain` -- so a
    condition that omits `textComparison` is dropped on import."""
    item_id = _id_of(item)
    return TriggerCondition(
        type=ConditionType.ON_TRACKED_ITEM,
        category="condition",
        trackedItemID=item_id,
        inequality=None if inequality == Inequality.IS_EXACTLY else inequality,
        data={
            "inequality": inequality,
            "requiredValue": value,
            "trackedItemID": item_id,
            "textComparison": text_comparison,
        },
    )


def change_specialist_instructions(
    description: str | None = None,
    evaluation: str | None = None,
    summary: str | None = None,
    video: VideoPromptInstructions | None = None,
) -> TriggerEffect:
    """An effect that replaces the specialist instructions passed and leaves the rest as they are. Each
    replaces the whole of its instruction set: there is no appending. `<<...>>` markers are worked out once,
    when the effect fires; write `<=...=>` for one that should stay current, as the world's own text does.

    The ones not passed are written as the editor writes an unticked box: override false, text empty."""
    return TriggerEffect(
        type=EffectType.CHANGE_SPECIALIST_INSTRUCTIONS,
        data={
            "overrideDescription": description is not None,
            "descriptionRequest": description or "",
            "overrideEvaluation": evaluation is not None,
            "evaluationRequest": evaluation or "",
            "overrideSummary": summary is not None,
            "summaryRequest": summary or "",
            "overrideVideoPromptInstructions": video is not None,
            "videoPromptInstructions": asdict(video or VideoPromptInstructions()),
        },
    )
