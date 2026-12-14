# `iw.codegen` — from a world's JSON back to code

*Generated from the source by `reference.py`. Do not edit -- edit the library and re-run.*

For the round trip through the editor: you build a world here, paste it into Infinite Worlds, change things there (a generated cover image, a reworded block, a new tracked item), and want those changes in your code. Export the world and give its JSON to `generate`.

```python
export = pathlib.Path("my_world_export.json").read_text()
print(iw.codegen.generate(export))          # the code for the whole world
print(iw.codegen.generate(export, world))   # only what changed, for the world your code builds
```

The code uses the `iw` objects only, so what an engine such as `plot` built comes back as the objects it built. Ids are left out: each object gets a fresh one when the code runs, and a reference to an object goes through its variable (`trackedItemID=supplies.id`). [Tutorial 1, notebook 2](../worlds/tutorial_iw/2_from_the_editor/world.ipynb) shows both uses.

## The objects

## The functions

### `generate(target: str, world: World | None = None) -> str`

The Python that gives the world whose JSON is `target`, such as an export from the editor: statements on `world`, the world your code builds, in sections. Without `world`, or with an empty one, the code starts from `world = iw.World()` and builds the whole world; with one, it makes only the changes, to go after the world is assembled and before it is saved. Objects are matched by name, then by id; effects, conditions and other unnamed objects by position. A changed text is written out in full, with each tracked item it names written through the item's variable: `f"I have {gold.as_substitution()}"`.
