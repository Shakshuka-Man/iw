# `iw.tools` — helpers

*Generated from the source by `reference.py`. Do not edit -- edit the library and re-run.*

The convenience constructors for the trigger payloads that are a trap to write by hand. **Nothing here is part of the world format** — that is what `iw` mirrors, one field for one field. `set_tracked_item` and `tracked_item_is` take a tracked item and build the redundant condition or effect the engine wants, writing the item's id once instead of the two places that must agree. `change_specialist_instructions` writes the override flag of every instruction set, including the ones it leaves alone.

The basic tutorials build triggers from the raw `iw` objects; the advanced tutorials reach for these once writing them by hand stops scaling.

## The objects

## The functions

### `set_tracked_item(item: TrackedItem | str, value: str, action: TrackedItemAction = TrackedItemAction.SET, replace_with: str = '') -> TriggerEffect`

An effect that writes a tracked item: set it, or add to / subtract from it. On a text item, ADD appends -- with nothing in between, so include any line break yourself -- and SUBTRACT removes the text if present. With REPLACE, `value` is the text to find and `replace_with` what to swap in.

### `tracked_item_is(item: TrackedItem | str, value: str, inequality: Inequality = Inequality.IS_EXACTLY, text_comparison: TextComparison = TextComparison.CONTAINS) -> TriggerCondition`

A condition that reads a tracked item: fire while it is exactly / at least / at most `value`, or for a text item, while it does or does not contain it.

### `change_specialist_instructions(description: str | None = None, evaluation: str | None = None, summary: str | None = None, video: VideoPromptInstructions | None = None) -> TriggerEffect`

An effect that replaces the specialist instructions passed and leaves the rest as they are. Each replaces the whole of its instruction set: there is no appending. `<<...>>` markers are worked out once, when the effect fires; write `<=...=>` for one that should stay current, as the world's own text does.
