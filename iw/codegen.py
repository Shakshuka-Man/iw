"""`codegen` — Python source from a world's JSON, to bring work done in the editor back into code.

`generate(target)` writes the Python that builds the world in `target`, a world's JSON: for a world
made in the editor that you want to carry on in Python. `generate(target, world)` writes only what
turns `world`, the world your code builds, into it: for a world you built here, uploaded, and then changed
in the editor (a reworded block, a generated portrait).

    export = pathlib.Path("my_world_export.json").read_text()
    print(codegen.generate(export))          # the whole world
    print(codegen.generate(export, world))   # the changes, to paste in after the world is assembled

Either way the code is statements on `world`, in sections, each using only what the sections before it made:
the world's settings, the tracked items that instructions, characters and NPCs use, the instruction blocks,
the playable characters, the NPCs, the other tracked items, the triggers, and the settings that use tracked
items. It uses the `iw` objects only, so what an engine such as `plot` built comes back as the objects it
built. Ids are left out: each object gets a fresh one when the code runs, and a reference to an object goes
through its variable, by id (`trackedItemID=gold.id`) and in text (`f"I have {gold.as_substitution()}"`), so
the result matches in everything but the ids.
"""
from __future__ import annotations

import bisect
import builtins
import dataclasses
import keyword
import re
from collections import Counter
from enum import StrEnum
from typing import NamedTuple

from . import iw as model
from .iw import World

_WIDTH = 120

# The field holding each object's own id. It is never written: running the code gives the object a fresh
# one. Every other field holding an id is a reference, written as the referenced object's variable.
_OWN_ID = {
    model.TrackedItem: "id",
    model.InstructionBlock: "id",
    model.LoreBookEntry: "id",
    model.NPC: "id",
    model.PossibleCharacter: "characterId",
    model.TriggerEvent: "id",
    model.TriggerEffect: "id",
    model.TriggerCondition: "id",
}


class _List(NamedTuple):
    """One of the world's lists of named objects."""
    field: str      # the World field
    kind: str       # the word a variable name falls back on
    lookup: str     # its by-name lookup
    own: str        # its objects' own id field


_COLLECTIONS = [
    _List("trackedItems", "item", "tracked_items", "id"),
    _List("instructionBlocks", "block", "instruction_blocks", "id"),
    _List("loreBookEntries", "kib", "keyword_blocks", "id"),
    _List("NPCs", "npc", "npcs", "id"),
    _List("possibleCharacters", "character", "characters", "characterId"),
    _List("triggerEvents", "trigger", "triggers", "id"),
]
_SPECS = {spec.field: spec for spec in _COLLECTIONS}
_COLLECTION_FIELDS = set(_SPECS)

_BANNER = "#" * 64

# A tracked item in text: `<<$gold>>`, or `$gold` in a script or an expression.
_SUBSTITUTION = re.compile(r"<<\$(\w+)>>|\$(\w+)", re.ASCII)


class _Code(str):
    """Text that is already code, such as a variable name: written as it is, not quoted."""


@dataclasses.dataclass
class _Group:
    """A call, list or dict, written on one line if it fits, otherwise one item a line."""
    opener: str
    items: list[tuple[str, object]]  # (what goes before the item, such as "name=", the item's layout)
    closer: str
    packed: bool = False             # variable names, filled line by line rather than one a line


def _triple(text: str) -> bool:
    """Whether a text is written triple-quoted: it has line breaks and nothing that would need escaping, so long
    instructions and scripts read as written."""
    return "\n" in text and '"""' not in text and not text.endswith(('"', "\\")) \
        and all(char.isprintable() or char in "\n\t" for char in text)


def _string(text: str) -> str:
    """A string literal: triple-quoted where `_triple` says (raw, starting on the first line, when the text has
    backslashes); otherwise Python's own escaping, in double quotes where it can."""
    if _triple(text):
        return 'r"""' + text + '"""' if "\\" in text else '"""\\\n' + text + '"""'
    literal = repr(text)
    if literal.startswith("'") and '"' not in text:
        literal = f'"{literal[1:-1]}"'
    return literal


def _fstring(text: str, parts: list[str]) -> str:
    """An f-string giving `text`, from its pieces: plain text, and `_Code` for what goes in braces. Quoted as
    `_string` quotes the text."""
    if _triple(text):
        body = "".join("{" + part + "}" if isinstance(part, _Code) else part.replace("{", "{{").replace("}", "}}")
                       for part in parts)
        return ('rf"""' if "\\" in text else 'f"""\\\n') + body + '"""'
    quote = "'" if '"' in text and "'" not in text else '"'
    escapes = {"\\": "\\\\", quote: "\\" + quote, "{": "{{", "}": "}}", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    body = "".join("{" + part + "}" if isinstance(part, _Code)
                   else "".join(escapes.get(char) or (char if char.isprintable() else repr(char)[1:-1]) for char in part)
                   for part in parts)
    return f"f{quote}{body}{quote}"


def _plain(value, translate: dict | None = None):
    """A value as comparable data: objects as their fields without their own ids, enums as their strings,
    booleans kept apart from numbers, and each string through `translate` (one world's ids to the other's)."""
    if dataclasses.is_dataclass(value):
        own = _OWN_ID.get(type(value))
        return type(value).__name__, {field.name: _plain(getattr(value, field.name), translate)
                                      for field in dataclasses.fields(value) if field.name != own}
    if isinstance(value, bool):
        return "bool", value
    if isinstance(value, str):
        value = str(value)
        return translate.get(value, value) if translate else value
    if isinstance(value, list):
        return [_plain(item, translate) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item, translate) for key, item in value.items()}
    return value


def _is_default(field: dataclasses.Field, value) -> bool:
    if field.default is not dataclasses.MISSING:
        return _plain(value) == _plain(field.default)
    if field.default_factory is not dataclasses.MISSING:
        return _plain(value) == _plain(field.default_factory())
    return False


def _strings(value):
    """Every string in a value, except objects' own ids: where a reference to another object can be."""
    if dataclasses.is_dataclass(value):
        own = _OWN_ID.get(type(value))
        for field in dataclasses.fields(value):
            if field.name != own:
                yield from _strings(getattr(value, field.name))
    elif isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def _layout(value, ref, skip: tuple[str, ...] = ()):
    """How to write a value. `ref` gives the code for a string that is the id of an object with a variable,
    and None for any other string. An object is written with the fields that differ from their defaults,
    leaving out its own id and the fields in `skip`, and with its type and category first, to say what it is."""
    if isinstance(value, _Code):
        return value
    if dataclasses.is_dataclass(value):
        own = _OWN_ID.get(type(value))
        fields = sorted(dataclasses.fields(value), key=lambda field: field.name not in ("type", "category"))
        items = [(f"{field.name}=", _layout(getattr(value, field.name), ref))
                 for field in fields
                 if field.name != own and field.name not in skip and not _is_default(field, getattr(value, field.name))]
        return _Group(f"iw.{type(value).__name__}(", items, ")")
    if isinstance(value, StrEnum):
        return _Code(f"iw.{type(value).__name__}.{value.name}")
    if isinstance(value, str):
        return _Code(ref(value) or _string(value))
    if isinstance(value, list):
        return _Group("[", [("", _layout(item, ref)) for item in value], "]")
    if isinstance(value, dict):
        return _Group("{", [(f"{_string(key)}: ", _layout(item, ref)) for key, item in value.items()], "}")
    return _Code(repr(value))


def _flat(node) -> str:
    if isinstance(node, str):
        return node
    return node.opener + ", ".join(prefix + _flat(item) for prefix, item in node.items) + node.closer


def _format(node, indent: int, room: int) -> str:
    """A layout written from column `indent`: on one line if it fits in `room` characters."""
    flat = _flat(node)
    if isinstance(node, str) or ("\n" not in flat and len(flat) <= room):
        return flat
    pad = " " * (indent + 4)
    if node.packed:
        lines = [""]
        for prefix, item in node.items:
            piece = f"{prefix}{_flat(item)},"
            if lines[-1] and len(pad) + len(lines[-1]) + 1 + len(piece) > _WIDTH:
                lines.append(piece)
            else:
                lines[-1] = f"{lines[-1]} {piece}" if lines[-1] else piece
        body = [pad + line for line in lines]
    else:
        body = [f"{pad}{prefix}{_format(item, indent + 4, _WIDTH - indent - 5 - len(prefix))},"
                for prefix, item in node.items]
    return "\n".join([node.opener, *body, " " * indent + node.closer])


def _statement(target: str, node, operator: str = "=") -> str:
    head = f"{target} {operator} "
    return head + _format(node, 0, _WIDTH - len(head))


def _join(statements: list[str]) -> str:
    """Statements, with a blank line on each side of one that takes several lines."""
    lines = []
    for position, statement in enumerate(statements):
        if position and ("\n" in statement or "\n" in statements[position - 1]):
            lines.append("")
        lines.append(statement)
    return "\n".join(lines)


def _events(world: model.World, listed: list[str]) -> list[str]:
    """The world's `conditions` as `to_dict` writes them, were `listed` the ones listed by hand."""
    return model.World(triggerEvents=world.triggerEvents, conditions=listed).to_dict()["conditions"]


class _Names:
    """Variable names made from objects' names, each used once, and none hiding a builtin or another name the
    code uses."""

    def __init__(self, *taken: str):
        self.used = set(dir(builtins)) | set(keyword.kwlist) | {"iw", "world", *taken}

    def new(self, name: str, kind: str) -> str:
        base = re.sub(r"_+", "_", re.sub(r"\W", "_", name.replace("&", " and "), flags=re.ASCII))
        base = base.strip("_").lower() or kind
        if base[0].isdigit():
            base = f"{kind}_{base}"
        candidate, number = base, 2
        if candidate in self.used:
            candidate = f"{base}_{kind}"
        while candidate in self.used:
            candidate, number = f"{base}_{kind}_{number}", number + 1
        self.used.add(candidate)
        return candidate


def _forward(trigger: model.TriggerEvent, waiting: set[str]) -> tuple[str, ...]:
    """Which of a trigger's lists refer to a trigger whose variable isn't defined yet (`waiting` holds those
    triggers' ids): they are set after every trigger is defined."""
    return tuple(name for name in ("triggerConditions", "triggerEffects")
                 if any(text in waiting for text in _strings(getattr(trigger, name))))




def _match(current: list, wanted: list, own: str) -> dict[int, int]:
    """Which object of `current` each object of `wanted` is, by position: by name first (in order, for a name
    used more than once), then by id among the rest."""
    by_name: dict[str, list[int]] = {}
    for position, obj in enumerate(current):
        by_name.setdefault(obj.name, []).append(position)
    pairs = {}
    for position, obj in enumerate(wanted):
        if by_name.get(obj.name):
            pairs[position] = by_name[obj.name].pop(0)
    taken = set(pairs.values())
    by_id = {getattr(obj, own): position for position, obj in enumerate(current) if position not in taken}
    for position, obj in enumerate(wanted):
        if position not in pairs and (match := by_id.pop(getattr(obj, own), None)) is not None:
            pairs[position] = match
    return pairs


def _longest_increasing(values: list[int]) -> set[int]:
    """The positions of a longest increasing subsequence of `values`."""
    tail_values, tails, previous = [], [], []
    for position, value in enumerate(values):
        length = bisect.bisect_left(tail_values, value)
        if length == len(tail_values):
            tail_values.append(value)
            tails.append(position)
        else:
            tail_values[length], tails[length] = value, position
        previous.append(tails[length - 1] if length else None)
    result, position = set(), tails[-1] if tails else None
    while position is not None:
        result.add(position)
        position = previous[position]
    return result


@dataclasses.dataclass
class _Part:
    """A run of statements in one section."""
    section: str
    field: str | None = None                                       # the list whose objects it places, if any
    statements: list[str] = dataclasses.field(default_factory=list)
    used: set[str] = dataclasses.field(default_factory=set)        # the lists whose lookups the statements use


class _Patch:
    """Works out the statements that turn `world` into `target`. `aliased` holds the tracked items (positions in
    the target) the world already has and the code refers to: each gets a variable of its own."""

    def __init__(self, world: model.World, target: model.World, aliased: frozenset[int] = frozenset()):
        self.world, self.target = world, target
        self.empty = _plain(world) == _plain(model.World())
        self.names = _Names(*(spec.lookup for spec in _COLLECTIONS))
        self.pairs = {}         # list field -> {position in target: position in world}
        self.stable = {}        # list field -> the positions in the target of the objects that stay where they are
        self.translate = {}     # a target object's id -> its counterpart's id, or a marker for a new object
        self.refs = {}          # a target object's id -> (its list, its position in the target)
        self.new = {}           # list field -> {position in target: the new object's variable}
        self.counts = {}        # list field -> how many of the world's objects have each name
        self.by_name = set()    # list fields whose by-name lookup the code uses
        self.positional = {}    # (list field, position in world) -> variable, for names used more than once
        self.places = {}        # list field -> the list as the code has left it so far
        self.parts: list[_Part] = []

        for spec in _COLLECTIONS:
            current, wanted = getattr(world, spec.field), getattr(target, spec.field)
            pairs = self.pairs[spec.field] = _match(current, wanted, spec.own)
            matched = sorted(pairs)
            self.stable[spec.field] = {matched[place] for place in _longest_increasing([pairs[p] for p in matched])}
            self.counts[spec.field] = Counter(obj.name for obj in current)
            self.new[spec.field] = {}
            for position, obj in enumerate(wanted):
                own_id = getattr(obj, spec.own)
                self.refs[own_id] = (spec, position)
                if position in pairs:
                    self.translate[own_id] = getattr(current[pairs[position]], spec.own)
                else:
                    variable = self.new[spec.field][position] = self.names.new(obj.name, spec.kind)
                    self.translate[own_id] = ("new", variable)

        items = target.trackedItems
        handles = Counter(item.variable_name for item in items)
        # A substitution's name -> the tracked item (position in the target); a name two items share is left as text.
        self.substitutions = {item.variable_name: position for position, item in enumerate(items)
                              if handles[item.variable_name] == 1}
        self.uses = [self.items_in(item) for item in items]
        self.aliases = {position: self.names.new(items[position].name, "item") for position in sorted(aliased)
                        if self.counts["trackedItems"][world.trackedItems[self.pairs["trackedItems"][position]].name] == 1}
        self.referenced = set()  # the tracked items the world already has that the code refers to
        self.available = set()   # the tracked items text can refer to: defined, and with their names as in the target

    # --- What a value refers to

    def items_in(self, value) -> set[int]:
        """The tracked items (positions in the target) that `value` uses: by id, or by a substitution."""
        found = set()
        for text in _strings(value):
            if (ref := self.refs.get(text)) and ref[0].field == "trackedItems":
                found.add(ref[1])
            for match in _SUBSTITUTION.finditer(text):
                if (position := self.substitutions.get(match[1] or match[2])) is not None:
                    found.add(position)
        return found

    def refers(self, value) -> bool:
        """Whether `value` refers to an object of the target: by id, or to a tracked item by a substitution."""
        return bool(self.items_in(value)) or any(text in self.refs for text in _strings(value))

    def early_items(self) -> set[int]:
        """The tracked items that the instructions, the instruction blocks, the characters and the NPCs use, and
        the tracked items those use."""
        target = self.target
        early = set().union(*(self.items_in(value) for value in (
            target.instructions, target.instructionBlocks, target.loreBookEntries, target.possibleCharacters,
            target.NPCs)))
        waiting = list(early)
        while waiting:
            for position in self.uses[waiting.pop()] - early:
                early.add(position)
                waiting.append(position)
        return early

    def ordered(self, positions: set[int]) -> list[int]:
        """Tracked items in target order, except that each comes after the others among them that it uses. Of
        two that use each other, the first in the target comes first, with the other's name as plain text."""
        order, seen = [], set()
        for start in sorted(positions):
            if start in seen:
                continue
            seen.add(start)
            stack = [(start, iter(sorted(self.uses[start] & positions)))]
            while stack:
                position, uses = stack[-1]
                for used in uses:
                    if used not in seen:
                        seen.add(used)
                        stack.append((used, iter(sorted(self.uses[used] & positions))))
                        break
                else:
                    stack.pop()
                    order.append(position)
        return order

    # --- The code for objects and strings

    def current(self, spec: _List, position: int) -> str:
        """The code for an object of the world as it was before the changes: by name, or by position when its
        name is used more than once."""
        self.part.used.add(spec.field)
        obj = getattr(self.world, spec.field)[position]
        if self.counts[spec.field][obj.name] == 1:
            self.by_name.add(spec.field)
            return f"{spec.lookup}[{_string(obj.name)}]"
        if (spec.field, position) not in self.positional:
            self.positional[spec.field, position] = self.names.new(f"{spec.kind} {position}", spec.kind)
        return self.positional[spec.field, position]

    def existing(self, spec: _List, position: int) -> str:
        """The code for an object of the target that the world already has."""
        if spec.field == "trackedItems" and position in self.aliases:
            return self.aliases[position]
        return self.current(spec, self.pairs[spec.field][position])

    def handle(self, spec: _List, position: int) -> str:
        """The code for an object of the target, where other code refers to it."""
        if position in self.new[spec.field]:
            return self.new[spec.field][position]
        if spec.field == "trackedItems":
            self.referenced.add(position)
        return self.existing(spec, position)

    def ref(self, text: str) -> str | None:
        """The code for a string: an object's id through the object, a text with substitutions of tracked items
        that are available as an f-string through the items, and None for any other string."""
        if (found := self.refs.get(text)) is not None:
            spec, position = found
            return f"{self.handle(spec, position)}.{spec.own}"
        parts, start = [], 0
        for match in _SUBSTITUTION.finditer(text):
            position = self.substitutions.get(match[1] or match[2])
            if position is None or position not in self.available:
                continue
            item = self.handle(_SPECS["trackedItems"], position)
            parts += [text[start:match.start()],
                      _Code(f"{item}.as_substitution({'' if match[1] else 'brackets=False'})")]
            start = match.end()
        return _fstring(text, [*parts, text[start:]]) if parts else None

    # --- Statements

    def begin(self, section: str, field: str | None = None) -> None:
        self.part = _Part(section, field)
        self.parts.append(self.part)

    def assign(self, expression: str, value) -> None:
        self.part.statements.append(_statement(expression, _layout(value, self.ref)))

    def diff(self, expression: str, current, wanted) -> None:
        """Statements that make `current`, written `expression`, equal `wanted`."""
        if _plain(current) == _plain(wanted, self.translate):
            return
        if dataclasses.is_dataclass(current) and type(current) is type(wanted) \
                and getattr(current, "type", None) == getattr(wanted, "type", None):
            own = _OWN_ID.get(type(current))
            for field in dataclasses.fields(current):
                if field.name != own:
                    self.diff(f"{expression}.{field.name}", getattr(current, field.name), getattr(wanted, field.name))
        elif isinstance(current, list) and isinstance(wanted, list) and current and len(current) == len(wanted) \
                and all(dataclasses.is_dataclass(item) for item in current + wanted):
            for position, (item, wanted_item) in enumerate(zip(current, wanted)):
                self.diff(f"{expression}[{position}]", item, wanted_item)
        elif isinstance(current, dict) and isinstance(wanted, dict):
            for key in current.keys() - wanted.keys():
                self.part.statements.append(f"del {expression}[{_string(key)}]")
            for key, value in wanted.items():
                if key in current:
                    self.diff(f"{expression}[{_string(key)}]", current[key], value)
                else:
                    self.assign(f"{expression}[{_string(key)}]", value)
        else:
            self.assign(expression, wanted)

    def paragraph(self, start: int) -> None:
        """The statements from `start` on as one paragraph: the changes to one object."""
        statements = self.part.statements
        if len(statements) - start > 1:
            statements[start:] = ["\n".join(statements[start:])]

    def objects(self, spec: _List) -> None:
        """A list's new objects, the changes to the ones the world has, and their places in the list. A new
        trigger's list that refers to a new trigger defined after it is set once every new trigger is defined."""
        current, wanted = getattr(self.world, spec.field), getattr(self.target, spec.field)
        waiting = {getattr(wanted[position], spec.own) for position in self.new[spec.field]}
        later = []
        for position, variable in self.new[spec.field].items():
            obj = wanted[position]
            deferred = _forward(obj, waiting) if isinstance(obj, model.TriggerEvent) else ()
            self.part.statements.append(_statement(variable, _layout(obj, self.ref, skip=deferred)))
            later += [(variable, name, getattr(obj, name)) for name in deferred]
            waiting.discard(getattr(obj, spec.own))
        if later:
            self.part.statements.append("# Trigger lists that refer to triggers defined after them\n" + _join(
                [_statement(f"{variable}.{name}", _layout(value, self.ref)) for variable, name, value in later]))
        for position, match in sorted(self.pairs[spec.field].items()):
            if _plain(current[match]) != _plain(wanted[position], self.translate):
                start = len(self.part.statements)
                self.diff(self.current(spec, match), current[match], wanted[position])
                self.paragraph(start)
        self.place(spec, range(len(wanted)), remove=True)

    def tracked_items(self, positions: set[int], remove: bool) -> None:
        """Tracked items, each after the ones it uses: the new ones defined, the world's ones changed."""
        spec = _SPECS["trackedItems"]
        current, wanted, pairs = self.world.trackedItems, self.target.trackedItems, self.pairs["trackedItems"]
        for position in self.ordered(positions):
            if position in self.new["trackedItems"]:
                self.part.statements.append(_statement(self.new["trackedItems"][position],
                                                       _layout(wanted[position], self.ref)))
            else:
                start = len(self.part.statements)
                if position in self.aliases:
                    self.part.statements.append(f"{self.aliases[position]} = {self.current(spec, pairs[position])}")
                if _plain(current[pairs[position]]) != _plain(wanted[position], self.translate):
                    self.diff(self.existing(spec, position), current[pairs[position]], wanted[position])
                self.paragraph(start)
            self.available.add(position)
        self.place(spec, sorted(positions), remove)

    def place(self, spec: _List, positions, remove: bool) -> None:
        """Put the objects at `positions` (in the target) in their places in the list: take out the ones that
        moved and, with `remove`, the ones the target doesn't have; then put in, in order, the ones that are new
        and the ones that moved. The objects already in order stay where they are."""
        field, current = spec.field, getattr(self.world, spec.field)
        pairs, stable = self.pairs[field], self.stable[field]
        stays = {pairs[position]: position for position in stable}  # position in world -> position in target
        places = self.places.setdefault(field, [("world", position) for position in range(len(current))])

        def target_position(entry) -> int | None:
            return entry[1] if entry[0] == "target" else stays.get(entry[1])

        out = []
        gone = sorted(set(range(len(current))) - set(pairs.values())) if remove else []
        moved = {pairs[position]: position for position in positions if position in pairs and position not in stable}
        for position in sorted([*gone, *moved]):
            code = self.existing(spec, moved[position]) if position in moved else self.current(spec, position)
            out.append(f"world.{field}.remove({code})")
            places.remove(("world", position))
        appends = []
        for position in positions:
            if position in stable:
                continue
            code = self.new[field][position] if position in self.new[field] else self.existing(spec, position)
            index = len(places)  # just after the last object before it in the target
            while index and (target_position(places[index - 1]) is None or target_position(places[index - 1]) > position):
                index -= 1
            if index == len(places):
                appends.append(code)
            else:
                out += self.appended(field, appends) + [f"world.{field}.insert({index}, {code})"]
                appends = []
            places.insert(index, ("target", position))
        self.part.statements += out + self.appended(field, appends)

    @staticmethod
    def appended(field: str, variables: list[str]) -> list[str]:
        if len(variables) == 1:
            return [f"world.{field}.append({variables[0]})"]
        if variables:
            return [_statement(f"world.{field}", _Group("[", [("", _Code(v)) for v in variables], "]", packed=True), "+=")]
        return []

    # --- The whole

    def code(self) -> str:
        target, world = self.target, self.world
        scalars = [field for field in dataclasses.fields(model.World)
                   if field.name not in _COLLECTION_FIELDS and field.name not in ("instructions", "conditions")]
        late = {field.name for field in scalars if self.refers(getattr(target, field.name))}
        early = self.early_items()

        self.begin("WORLD SETTINGS")
        for field in scalars:
            if field.name not in late:
                self.diff(f"world.{field.name}", getattr(world, field.name), getattr(target, field.name))
        self.begin("TRACKED ITEMS USED BY INSTRUCTIONS, CHARACTERS AND NPCS", "trackedItems")
        self.tracked_items(early, remove=False)
        self.begin("INSTRUCTION BLOCKS")
        self.diff("world.instructions", world.instructions, target.instructions)
        for section, field in (("INSTRUCTION BLOCKS", "instructionBlocks"), ("INSTRUCTION BLOCKS", "loreBookEntries"),
                               ("PLAYABLE CHARACTERS", "possibleCharacters"), ("NPCS", "NPCs")):
            self.begin(section, field)
            self.objects(_SPECS[field])
        self.begin("OTHER TRACKED ITEMS", "trackedItems")
        self.tracked_items(set(range(len(target.trackedItems))) - early, remove=True)
        self.begin("TRIGGERS", "triggerEvents")
        self.objects(_SPECS["triggerEvents"])
        # The listed events, compared as to_dict writes them: the events the triggers use are added to the list.
        wanted_events = _events(target, target.conditions)
        if _events(target, world.conditions) != wanted_events:
            self.begin("TRIGGERS")
            self.assign("world.conditions", wanted_events)
        self.begin("WORLD SETTINGS THAT USE TRACKED ITEMS")
        for field in scalars:
            if field.name in late:
                self.diff(f"world.{field.name}", getattr(world, field.name), getattr(target, field.name))
        return self.assemble()

    def assemble(self) -> str:
        """The sections, each part with the lookups it is the first to need. A list's lookups come before any
        change to the list, so a position in it is still the world's."""
        parts = [part for part in self.parts if part.statements]
        if not parts:
            return "# No differences: the world already matches.\n"
        used = set().union(*(part.used for part in parts))
        placed, sections = set(), {}
        for part in parts:
            lookups = []
            for spec in _COLLECTIONS:
                if spec.field in (part.used | ({part.field} & used)) - placed:
                    placed.add(spec.field)
                    if spec.field in self.by_name:
                        lookups.append(f"{spec.lookup} = {{{spec.kind}.name: {spec.kind} for {spec.kind} in world.{spec.field}}}")
                    lookups += [f"{variable} = world.{field}[{position}]"
                                for (field, position), variable in self.positional.items() if field == spec.field]
            body = _join(part.statements)
            sections.setdefault(part.section, []).append("\n".join(lookups) + "\n\n" + body if lookups else body)
        blocks = [f"{_BANNER}\n# {section}\n{_BANNER}\n\n" + "\n\n".join(bodies) for section, bodies in sections.items()]
        if self.empty:
            blocks.insert(0, "import iw\n\nworld = iw.World()")
        return "\n\n\n".join(blocks) + "\n"


def generate(target: str, world: World | None = None) -> str:
    """The Python that gives the world whose JSON is `target`, such as an export from the editor: statements on
    `world`, the world your code builds, in sections. Without `world`, or with an empty one, the code starts
    from `world = iw.World()` and builds the whole world; with one, it makes only the changes, to go after the
    world is assembled and before it is saved. Objects are matched by name, then by id; effects, conditions and
    other unnamed objects by position. A changed text is written out in full, with each tracked item it names
    written through the item's variable: `f"I have {gold.as_substitution()}"`."""
    wanted = model.World.from_json(target)
    world = world if world is not None else model.World()
    # The first pass finds the tracked items of the world that the code refers to; the second gives each a variable.
    first = _Patch(world, wanted)
    code = first.code()
    if not first.referenced:
        return code
    return _Patch(world, wanted, frozenset(first.referenced)).code()
