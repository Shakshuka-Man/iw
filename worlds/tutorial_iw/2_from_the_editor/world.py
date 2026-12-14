# %% [markdown]
# # Tutorial 2 — From the editor back to code
#
# You won't do everything in Python. Once the world is in Infinite Worlds, the editor is the quickest place to
# generate a cover image, reword the instructions while you playtest, or add a tracked item you turn out to need.
# But then the world in Infinite Worlds and the world your code builds have drifted apart, and the next build
# from your code would quietly throw those changes away.
#
# `iw.codegen.generate` brings them back. Give it the JSON of the world as it should be, exported from the
# editor, and it writes the Python for it. Give it your own world as well, and it writes only what changed.
#
# `export.json`, beside this notebook, stands in for that export: it is the world built further down, after a
# few changes of the kind you would make in the editor.

# %%
import pathlib

import iw

# This notebook's folder, whether it runs as a notebook or as a script.
FOLDER = pathlib.Path(__file__).parent if "__file__" in globals() else pathlib.Path.cwd()
EXPORT = (FOLDER / "export.json").read_text()

# %% [markdown]
# ## A world made in the editor
#
# With only the JSON, you get the code for the whole world. It starts from an empty `iw.World()` and builds it
# up in sections, each using only what the sections above it made, so a tracked item comes before the
# instructions that mention it. Ids are left out, because each object gets a new one when the code runs. Where a
# text names a tracked item, the code goes through the item's variable, `{days_on_the_island.as_substitution()}`,
# so renaming the item in your code renames it in the text too.

# %%
print(iw.codegen.generate(EXPORT))

# %% [markdown]
# Paste that into a notebook of your own, and from then on the world is built in Python.
#
# ## A world your code builds
#
# More often, the world started here. This is the world as our code builds it, before it went to the editor:

# %%
world = iw.World(
    title="Bones in the Ocean",
    description="A psychological horror: you keep the lighthouse on an uninhabited island, alone, and the "
                "isolation is wearing you down.",
    instructions="This adventure is a psychological horror set on Rona, an uninhabited island in the Outer "
                 "Hebrides. I am the newly appointed lighthouse keeper, alone for six months.",
    firstInput="I step off the boat, onto the beach, feeling the shale crunch underfoot.",
    skills=["Mechanics", "Mental Resilience"],
)

# %% [markdown]
# Give `generate` this world as well, and it writes only what is different:

# %%
code = iw.codegen.generate(EXPORT, world)
print(code)

# %% [markdown]
# The changes are statements on `world`, in the same sections. Objects are matched by name, so the ids the editor
# kept don't matter. What the editor added is defined in full, what it deleted is removed, and a changed text,
# like the instructions here, is written out whole.
#
# In your own project, paste them in after the world is assembled and before it is saved, and then, if you like,
# move each change into the code that makes that object. Here, we run them instead, and ask again: nothing is left
# to change.

# %%
exec(code)
print(iw.codegen.generate(EXPORT, world))

# %% [markdown]
# ## Output

# %%
print(world.summary())
pathlib.Path("bones_in_the_ocean_from_the_editor.json").write_text(world.to_json())

# %% [markdown]
# ## Where to go next
#
# **Next:** `tutorial_iw_3_instruction_blocks` — the island itself, and the keyword blocks that make it deep for
# free.
