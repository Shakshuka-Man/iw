import copy
import warnings
from dataclasses import dataclass, field
from . import iw, tools

# Cap on the states one reachability search may visit. A search runs over the product of the stages of
# a plotline and everything it transitively `requires`, so it is exponential in the size of that
# cluster in the worst case. Past the cap we give up on the cluster and say so, rather than grinding.
_MAX_SEARCH_STATES = 200_000


class PlotReachabilityWarning(UserWarning):
    """A plot stage some character can never reach. Not necessarily a bug -- a character-gated branch
    is unreachable to everyone else by design -- so this warns rather than raises."""


class PlotContentWarning(UserWarning):
    """An instruction block or tracked item whose value may not be what the author intended: two
    plotlines fighting over it, or a stage that leaves a stale value in place. Both can be deliberate,
    so these warn rather than raise."""


@dataclass
class PlotStageDetails:
    """One layer of a plot stage's content, re-applied every turn the stage is active: the text of each
    instruction block, the value of each tracked item, and any extra effects. `characters` scopes the
    layer -- empty means everyone (see PlotStage)."""
    characters: iw.PossibleCharacter | list[iw.PossibleCharacter] = field(default_factory=list)
    instruction_blocks: dict[iw.InstructionBlock, str] = field(default_factory=dict)
    tracked_items: dict[iw.TrackedItem, str] = field(default_factory=dict)
    additional_effects: list[iw.TriggerEffect] = field(default_factory=list)

# PlotStage, PlotTransition and Plotline are `eq=False`: each is an identity, not a value -- two stages
# with the same content are still two places the plot can be -- so they compare and hash by identity,
# and can key a dict or sit in a set as themselves.
@dataclass(eq=False)
class PlotStage:
    """A state the plot can be in. Its content comes in layers: `plot_details` is what everyone sees
    while the plot is here (so it must not name characters), and each entry in
    `character_specific_plot_details` names the characters it applies to and is applied *after*
    `plot_details` -- so it can override the same instruction block or tracked item for those
    characters. A character may appear in at most one of these entries.

    A stage does not declare that it is the first one. By default the plotline starts at whichever stage
    nothing transitions into, and exactly one stage must fit that description -- name a `starting_stage`
    on the `Plotline` when that is not true of your plot. Both fields may be assigned after
    construction, which is what lets you declare a stage, wire the transition that reaches it, and only
    then write the content you arrive at -- the order the plot actually reads in.

    `description` is for you, not for the engine: nothing reads it but the warnings and errors below,
    and the debug-only `<name> Stage Details` item that lists every stage and transition. A complaint
    about "stage '3'" tells you nothing when you have thirty of them; one about "stage '3' (the secret
    passage)" tells you where to look."""
    plot_details: PlotStageDetails | None = None
    character_specific_plot_details: list[PlotStageDetails] = field(default_factory=list)
    internal_id: str | None = None
    description: str | None = None

@dataclass(eq=False)
class PlotTransition:
    starting_stage: PlotStage | list[PlotStage]
    ending_stage: PlotStage
    transition_event: str = None
    trigger_on_scenario: str = None
    show_message: str | None = None
    end_game: bool = False
    can_continue: bool | None = None
    # Cross-plotline "synergy" gates: PlotStages belonging to *other* plotlines. Stages from the same
    # plotline are OR'd (any one qualifies); different plotlines are AND'd (each must hold). You must
    # list every qualifying stage explicitly -- e.g. for "Fire adept or beyond" you pass the adept,
    # expert AND master stages. We deliberately do NOT provide a "this stage and everything after it"
    # shorthand: that would only be meaningful for strictly linear plotlines, and plotlines are not
    # assumed to be linear (a stage can branch), so there is no well-defined "after".
    requires: list[PlotStage] = field(default_factory=list)
    # Set once, on the turn the transition fires -- unlike a PlotStage's tracked_items, which are
    # re-applied every turn the stage is active.
    tracked_items: dict[iw.TrackedItem, str] = field(default_factory=dict)
    additional_conditions: list[iw.TriggerCondition] = field(default_factory=list)
    additional_effects: list[iw.TriggerEffect] = field(default_factory=list)
    characters: iw.PossibleCharacter | list[iw.PossibleCharacter] = field(default_factory=list)
    internal_id: str | None = None

@dataclass(eq=False)
class Plotline:
    """A named plot: stages + transitions that advance independently of other plotlines, with its own
    stage tracker, per-turn gate, and situation-slot pool (all namespaced by `name`). The trackers are
    resolved during the build (on an internal copy -- your object is left untouched); pass your own to
    control them, or leave them None to auto-create `<name> Stage` / `<name> Change`."""
    name: str
    plot_stages: list[PlotStage]
    plot_transitions: list[PlotTransition]
    plot_stage_tracker: iw.TrackedItem | None = None
    plot_change_tracker: iw.TrackedItem | None = None
    # Where the plot begins. Left None, it is deduced: the one stage nothing transitions into. Name it
    # when the transitions cannot say -- a plot that loops back to its opening has no such stage, and a
    # plot you want to begin partway through has more than one.
    starting_stage: PlotStage | None = None


def _as_list(value):
    """Coerce a single value or a list into a list (used for the single-or-list parameters, so the
    rest of the code -- and the type checker -- can treat them uniformly)."""
    return value if isinstance(value, list) else [value]


def _names_character(character, field) -> bool:
    """Does a `characters` field (of a transition or a details layer) name this character?

    Compare by characterId, never by object identity. The handler deep-copies the plotlines it is given,
    which clones the PossibleCharacters the stages and transitions point at -- so they are no longer the
    same objects as the ones in `world.possibleCharacters`. PossibleCharacter is `eq=False`, so `in`
    would be an identity test, and would silently never match."""
    if character is None:
        return False
    return character.characterId in {c.characterId for c in _as_list(field)}


def _stage_label(stage: PlotStage) -> str:
    """How a stage is named in a warning or an error. The internal id is what the emitted JSON uses, so
    it always appears; the description, if the author gave one, is what makes the message mean anything
    to them."""
    if stage.description:
        return f"{stage.internal_id!r} ({stage.description})"
    return repr(stage.internal_id)


@dataclass(eq=False)
class _SituationSlot:
    """One of a plotline's situation slots. At each stage it watches for one of that stage's outgoing
    situations, or for nothing. It is two tracked items: `info` names the situation being watched for,
    and `trigger` is a number the AI sets to 1 when that situation happens. While the slot is idle, the
    trigger is boring and not AI-updated, so the AI only ever updates the few slots the current stage
    uses, never one per situation in the plot.

    Nothing the AI does sets `trigger` back to 0. The stage triggers do that every turn (see `reset`),
    after everything that reads it."""
    number: int                    # 1-based: names the slot, and labels it in the encounter log
    info: iw.TrackedItem
    trigger: iw.TrackedItem

    @classmethod
    def create(cls, plotline_name: str, number: int) -> _SituationSlot:
        """A new, idle slot: info "N/A", trigger 0, both hidden and boring."""
        return cls(
            number=number,
            info=iw.TrackedItem(
                name=f"{plotline_name} Situation {number} Info",
                dataType=iw.TrackedItemDataType.TEXT,
                visibility=iw.TrackedItemVisibility.HIDDEN_BORING,
                initialValue="N/A",
            ),
            trigger=iw.TrackedItem(
                name=f"{plotline_name} Situation {number} Trigger",
                dataType=iw.TrackedItemDataType.NUMBER,
                visibility=iw.TrackedItemVisibility.HIDDEN_BORING,
                initialValue="0",
            ),
        )

    def happened(self) -> iw.TriggerCondition:
        """A fresh condition: the AI has marked the situation the slot is watching as happened."""
        return tools.tracked_item_is(self.trigger, "1", iw.Inequality.AT_LEAST)

    def watch(self, situation: str | None) -> list[iw.TriggerEffect]:
        """Effects pointing the slot at `situation`: its info shows it, and its trigger is made AI-only
        (not boring) and AI-updated, with instructions to become 1 when the situation is true. Given
        None, the slot goes idle: info "N/A", trigger boring and no longer AI-updated. Its update
        instructions are then left as they were -- with auto-update off they do nothing.

        Neither touches the trigger's value; that is `reset`'s job."""
        watching = situation is not None
        return [
            tools.set_tracked_item(self.info, situation if watching else "N/A"),
            iw.TriggerEffect(
                type=iw.EffectType.MODIFY_TRACKED_ITEM_DETAILS,
                trackedItemID=self.trigger.id,
                data={
                    "trackedItemID": self.trigger.id,
                    "overrideName": False,
                    "name": "",
                    "overrideDescription": False,
                    "description": "",
                    "overrideVisibility": True,
                    "visibility": (iw.TrackedItemVisibility.AI_ONLY if watching
                                   else iw.TrackedItemVisibility.HIDDEN_BORING),
                    "overrideAutoUpdate": True,
                    "autoUpdate": watching,
                    "overrideUpdateInstructions": watching,
                    "updateInstructions": (f"Set this to 1 whenever the following statement is true:\n"
                                           f"`{situation}`" if watching else ""),
                },
            ),
        ]

    def reset(self) -> iw.TriggerEffect:
        """An effect setting the trigger back to 0, ready for the AI to mark the next turn."""
        return tools.set_tracked_item(self.trigger, "0")


@dataclass(eq=False)
class _SituationSlotPool:
    """A plotline's situation slots, and which slot watches for which situation at each stage. The pool
    is sized to the stage with the most distinct outgoing situations; at every stage, its i-th situation
    goes to slot i."""
    slots: list[_SituationSlot]
    held_at: dict[PlotStage, dict[str, _SituationSlot]]   # stage -> {situation: the slot holding it there}

    @classmethod
    def for_plotline(cls, plotline: Plotline) -> _SituationSlotPool:
        """Deal each stage's distinct outgoing situations, in the order its transitions are listed, into
        a pool sized to the busiest stage. Expects the plotline's transitions to have been validated, so
        every starting stage is one of its own."""
        stage_situations: dict[PlotStage, list[str]] = {stage: [] for stage in plotline.plot_stages}
        for transition in plotline.plot_transitions:
            if transition.trigger_on_scenario is None:
                continue
            for stage in _as_list(transition.starting_stage):
                situations = stage_situations[stage]
                if transition.trigger_on_scenario not in situations:
                    situations.append(transition.trigger_on_scenario)
        slot_count = max((len(situations) for situations in stage_situations.values()), default=0)
        slots = [_SituationSlot.create(plotline.name, number) for number in range(1, slot_count + 1)]
        held_at = {
            stage: {situation: slots[index] for index, situation in enumerate(situations)}
            for stage, situations in stage_situations.items()
        }
        return cls(slots, held_at)

    def slot_for(self, stage: PlotStage, situation: str) -> _SituationSlot:
        """The slot watching for `situation` while the plot is at `stage`."""
        return self.held_at[stage][situation]

    def watch(self, stage: PlotStage) -> list[iw.TriggerEffect]:
        """Effects pointing every slot at `stage`'s situations: each slot watches for the situation it
        holds there, and any slot the stage does not use goes idle."""
        holding = {slot: situation for situation, slot in self.held_at[stage].items()}
        return [effect for slot in self.slots for effect in slot.watch(holding.get(slot))]

    def reset(self) -> list[iw.TriggerEffect]:
        """Effects setting every slot's trigger back to 0."""
        return [slot.reset() for slot in self.slots]


@dataclass(eq=False)
class _CompiledPlotline:
    """Everything the handler works out for one plotline, all resolved: the trackers it compiles to
    (yours if you supplied them, otherwise made for it), its situation slots, the stage it opens at, and
    its debug-only stage details item."""
    plotline: Plotline                 # the handler's deep copy
    stage_tracker: iw.TrackedItem
    change_tracker: iw.TrackedItem     # the shared one, under shared_gate
    situations: _SituationSlotPool
    initial_stage: PlotStage
    stage_details: iw.TrackedItem

    def at_stage(self, stage: PlotStage) -> iw.TriggerCondition:
        """A fresh condition: the stage tracker is exactly at `stage`. Built per call because every
        condition carries its own id."""
        return tools.tracked_item_is(self.stage_tracker, str(stage.internal_id))


class PlotlineHandler:
    """Builds the tracked items and trigger events that implement one or more plotlines on top of the
    raw `iw` trigger machinery. Construct with a world and a list of Plotlines, then call `run()` to
    add everything to that world, in place. The given plotlines are deep-copied first, so they are
    never modified -- the world is.

    With `shared_gate=False` (default) each plotline gets its own per-turn change gate, so plotlines
    advance independently and several may advance in the same turn. With `shared_gate=True` a single
    gate is shared, allowing at most one advance across all plotlines per turn."""

    def __init__(self, world: iw.World, plotlines: list[Plotline], shared_gate: bool = False):
        self.world = world
        # Work on deep copies so the caller's plotlines/stages/transitions are never mutated (ids and
        # trackers get resolved onto these copies, not the originals). Copying the whole list in one
        # call preserves cross-plotline `requires` references -- a stage referenced in `requires` and
        # the same stage inside its plotline copy to the one object.
        self.plotlines = copy.deepcopy(plotlines)
        self.shared_gate = shared_gate

        # Every stage and transition must belong to exactly one plotline (this also catches a stage or
        # transition accidentally listed twice). Reusing one across plotlines would corrupt id
        # assignment and ownership, so we reject it outright.
        seen = set()
        for plotline in self.plotlines:
            for item in [*plotline.plot_stages, *plotline.plot_transitions]:
                if item in seen:
                    raise ValueError("A plot stage or transition appears in more than one plotline.")
                seen.add(item)

        self.shared_change_tracker = None
        if shared_gate:
            self.shared_change_tracker = iw.TrackedItem(
                name="Plot Change",
                dataType=iw.TrackedItemDataType.NUMBER,
                visibility=iw.TrackedItemVisibility.HIDDEN,
                initialValue="1",
            )

        # Debugging only: the situations the AI marked as having happened this turn, across every
        # plotline. The first reset trigger of each turn restarts it; one trigger per slot appends to it.
        self.situation_encounters_tracker = iw.TrackedItem(
            name="Plot engine situation encounters",
            dataType=iw.TrackedItemDataType.TEXT,
            visibility=iw.TrackedItemVisibility.HIDDEN_BORING,
        )

        self.stage_owner: dict[PlotStage, Plotline] = {}           # stage -> owning plotline
        self._compiled: dict[Plotline, _CompiledPlotline] = {}     # plotline -> what it compiles to

        # Phase 1: check each plotline on its own and number its stages and transitions, recording which
        # plotline owns each stage. A transition's stages and its `requires` may name any plotline's
        # stages, so nothing can be compiled until every owner is known.
        for plotline in self.plotlines:
            self._setup_plotline(plotline)
            for stage in plotline.plot_stages:
                self.stage_owner[stage] = plotline

        # Phase 2: with every stage's owner known, check each plotline's transitions are well-formed, then
        # compile it. Then search the whole plot for content nobody can ever reach. Reachability is
        # cross-plotline (a `requires` gate reads other plotlines' stages), so it runs over all of them at
        # once.
        for plotline in self.plotlines:
            self._validate_transitions(plotline)
            self._compiled[plotline] = self._compile_plotline(plotline)

        # Content warnings first, so they are still emitted if reachability then finds a hard error.
        self._warn_contested_targets()
        for plotline in self.plotlines:
            self._warn_stale_content(plotline)
        self._validate_reachability()

    def _setup_plotline(self, plotline: Plotline):
        stages = plotline.plot_stages
        transitions = plotline.plot_transitions

        # Every referenced character must exist in the world's possibleCharacters.
        world_character_ids = {character.characterId for character in self.world.possibleCharacters}
        referenced = [
            *(character
              for stage in stages
              for details in self._stage_layers(stage)
              for character in _as_list(details.characters)),
            *(character for transition in transitions for character in _as_list(transition.characters)),
        ]
        for character in referenced:
            if character.characterId not in world_character_ids:
                raise ValueError(
                    f"Character {character.name!r} (plotline {plotline.name!r}) is not in the "
                    "world's possibleCharacters."
                )

        # A stage's everyone-layer applies to everyone, so it must not name characters; and a character
        # may be named by at most one of the stage's character-specific layers (two layers covering the
        # same character at the same stage would race to set the same blocks and items).
        for stage in stages:
            if stage.plot_details is not None and _as_list(stage.plot_details.characters):
                raise ValueError(
                    f"A stage's plot_details applies to everyone and must not name characters "
                    f"(plotline {plotline.name!r}); use character_specific_plot_details instead."
                )
            covered: dict[str, iw.PossibleCharacter] = {}
            for details in stage.character_specific_plot_details:
                characters = _as_list(details.characters)
                if not characters:
                    raise ValueError(
                        f"Every character_specific_plot_details entry must name at least one character "
                        f"(plotline {plotline.name!r}); use plot_details for content that applies to "
                        "everyone."
                    )
                for character in characters:
                    if character.characterId in covered:
                        raise ValueError(
                            f"Character {character.name!r} appears in more than one "
                            f"character_specific_plot_details entry on the same stage "
                            f"(plotline {plotline.name!r})."
                        )
                    covered[character.characterId] = character

        # `can_continue` is only meaningful on an end-game transition, where it is required.
        for transition in transitions:
            if transition.end_game and transition.can_continue is None:
                raise ValueError(
                    f"An end_game transition must set can_continue (plotline {plotline.name!r})."
                )
            if not transition.end_game and transition.can_continue is not None:
                raise ValueError(
                    f"can_continue may only be set on an end_game transition (plotline {plotline.name!r})."
                )

        self._assign_internal_ids(stages, transitions)

    def _compile_plotline(self, plotline: Plotline) -> _CompiledPlotline:
        """Resolve the plotline's trackers -- the ones you supplied, otherwise new ones namespaced by its
        name -- and work out its situation slots, the stage it opens at, and its stage details item.
        Needs its transitions validated first."""
        initial_stage = self._find_initial_stage(plotline)

        stage_tracker = plotline.plot_stage_tracker
        if stage_tracker is None:
            stage_tracker = iw.TrackedItem(
                name=f"{plotline.name} Stage",
                dataType=iw.TrackedItemDataType.NUMBER,
                visibility=iw.TrackedItemVisibility.HIDDEN,
            )
        # The tracker starts at the opening stage, rather than at a sentinel the start-of-game trigger
        # then replaces -- even a tracker you supplied, since a plot whose tracker starts elsewhere is at a
        # stage it never entered.
        stage_tracker.initialValue = str(initial_stage.internal_id)

        if self.shared_gate:
            change_tracker = self.shared_change_tracker
        else:
            change_tracker = plotline.plot_change_tracker
            if change_tracker is None:
                change_tracker = iw.TrackedItem(
                    name=f"{plotline.name} Change",
                    dataType=iw.TrackedItemDataType.NUMBER,
                    visibility=iw.TrackedItemVisibility.HIDDEN,
                    initialValue="1",
                )

        situations = _SituationSlotPool.for_plotline(plotline)
        return _CompiledPlotline(
            plotline=plotline,
            stage_tracker=stage_tracker,
            change_tracker=change_tracker,
            situations=situations,
            initial_stage=initial_stage,
            stage_details=self._build_stage_details(plotline, situations),
        )

    def _validate_transitions(self, plotline: Plotline):
        """A transition must have at least one starting stage, and may only reference stages of its own
        plotline (advancing another plotline's tracker would corrupt it). Checked once every stage's
        owner is known, so the reachability walk below can trust the graph."""
        for transition in plotline.plot_transitions:
            starting_stages = _as_list(transition.starting_stage)
            if not starting_stages:
                raise ValueError(
                    f"A PlotTransition must have at least one starting stage (plotline {plotline.name!r})."
                )
            for stage in starting_stages + [transition.ending_stage]:
                if self.stage_owner.get(stage) is not plotline:
                    raise ValueError(
                        f"A PlotTransition in plotline {plotline.name!r} references a stage that is "
                        "not in that plotline."
                    )

    def _written_targets(self, stage: PlotStage) -> dict[str, str]:
        """Everything any of a stage's layers writes, as {target id -> human label}. Keyed by id, so the
        same block written from two different layers (or two different plotlines) is recognised as one
        target."""
        targets: dict[str, str] = {}
        for details in self._stage_layers(stage):
            for block in details.instruction_blocks:
                targets[block.id] = f"Instruction block {block.name!r}"
            for tracked_item in details.tracked_items:
                targets[tracked_item.id] = f"Tracked item {tracked_item.name!r}"
        return targets

    def _warn_contested_targets(self):
        """Warn when the plot details of two plotlines write the same instruction block or tracked item.
        Stage content is re-applied *every turn*, so the two plotlines do not take turns -- both write it
        every turn, whichever plotline's stage trigger is emitted last wins, and the other's value never
        survives a turn. Usually this means one of them meant to use its own block."""
        writers: dict[str, tuple[str, set[str]]] = {}   # target id -> (label, names of writing plotlines)
        for plotline in self.plotlines:
            for stage in plotline.plot_stages:
                for target_id, label in self._written_targets(stage).items():
                    writers.setdefault(target_id, (label, set()))[1].add(plotline.name)
        for label, names in writers.values():
            if len(names) > 1:
                warnings.warn(
                    f"{label} is written by the plot details of more than one plotline "
                    f"({', '.join(sorted(names))}). Stage content is re-applied every turn, so these "
                    "plotlines overwrite each other: whichever is emitted last wins and the others never "
                    "survive a turn. Give each plotline its own block or item unless this is deliberate.",
                    PlotContentWarning,
                    stacklevel=2,
                )

    def _downstream_stages(self, plotline: Plotline) -> dict[PlotStage, set[PlotStage]]:
        """stage -> the stages reachable from it along this plotline's transitions. Deliberately ignores
        character gates and `requires`: for a warning about stale content we want every stage the plot
        could land on afterwards, not only those one character can force."""
        edges: dict[PlotStage, list[PlotStage]] = {}
        for transition in plotline.plot_transitions:
            for start in _as_list(transition.starting_stage):
                edges.setdefault(start, []).append(transition.ending_stage)
        downstream: dict[PlotStage, set[PlotStage]] = {}
        for stage in plotline.plot_stages:
            seen: set[PlotStage] = set()
            frontier = list(edges.get(stage, []))
            while frontier:
                later = frontier.pop()
                if later in seen:
                    continue
                seen.add(later)
                frontier.extend(edges.get(later, []))
            downstream[stage] = seen
        return downstream

    def _warn_stale_content(self, plotline: Plotline):
        """Warn when a stage leaves alone a block or item that an earlier stage of the same plotline
        sets. Nothing clears a block or item -- it holds its last value -- so arriving at a stage that
        does not write it means the *previous* stage's text is still showing, describing a situation the
        plot has already left. The usual fix is to have every stage of a plotline write the same set of
        blocks and items."""
        downstream = self._downstream_stages(plotline)
        written = {stage: self._written_targets(stage) for stage in plotline.plot_stages}
        reported: set[tuple[PlotStage, str]] = set()
        for stage in plotline.plot_stages:
            # In the order the stages are listed, so the warnings come out in a fixed order -- not the
            # order of a set, which follows memory addresses.
            later_stages = [later for later in plotline.plot_stages if later in downstream[stage]]
            for target_id, label in written[stage].items():
                for later in later_stages:
                    if target_id in written[later] or (later, target_id) in reported:
                        continue
                    reported.add((later, target_id))
                    later_label = _stage_label(later)
                    warnings.warn(
                        f"{label} is set at stage {_stage_label(stage)} of plotline {plotline.name!r}, "
                        f"but stage {later_label} -- which the plot can reach from there -- never sets "
                        f"it. Arriving at stage {later_label} leaves it still showing the earlier value.",
                        PlotContentWarning,
                        stacklevel=2,
                    )

    def _find_initial_stage(self, plotline: Plotline) -> PlotStage:
        """Where the plotline starts, and where every character starts, since stages are not
        character-gated.

        A named `starting_stage` settles it. Otherwise it is what the transitions say: the one stage
        nothing transitions into. Exactly one stage must fit. Two would mean two places to start, and
        the engine would set the stage tracker twice at game start; none means every stage sits
        downstream of another, so the plot has no way in (you have wired a closed cycle) -- which is
        legal, but only once you say where to enter it."""
        if plotline.starting_stage is not None:
            if plotline.starting_stage not in plotline.plot_stages:
                raise ValueError(
                    f"Plotline {plotline.name!r} names a starting_stage "
                    f"({_stage_label(plotline.starting_stage)}) that is not one of its own stages."
                )
            return plotline.starting_stage

        targeted = {transition.ending_stage for transition in plotline.plot_transitions}
        candidates = [stage for stage in plotline.plot_stages if stage not in targeted]
        if len(candidates) != 1:
            found = ", ".join(_stage_label(stage) for stage in candidates) or "none"
            raise ValueError(
                f"Plotline {plotline.name!r} must have exactly one initial stage -- a stage with no "
                f"transition into it, where every character starts -- but {len(candidates)} stages have "
                f"no transition into them ({found}). Give every other stage a transition that reaches "
                "it, or name the plotline's starting_stage to say where to begin."
            )
        return candidates[0]

    def _plotline_dependencies(self) -> dict[Plotline, set[Plotline]]:
        """plotline -> the *other* plotlines it reads: those owning a stage named in one of its
        transitions' `requires`. A plotline that reads nobody advances entirely on its own, so it can be
        decided without looking at any other plotline."""
        dependencies: dict[Plotline, set[Plotline]] = {plotline: set() for plotline in self.plotlines}
        for plotline in self.plotlines:
            for transition in plotline.plot_transitions:
                for stage in transition.requires:
                    owner = self.stage_owner.get(stage)
                    if owner is None:
                        raise ValueError(
                            "A PlotTransition 'requires' a stage that is not in any plotline."
                        )
                    if owner is not plotline:
                        dependencies[plotline].add(owner)
        return dependencies

    def _cluster(self, plotline: Plotline, dependencies: dict[Plotline, set[Plotline]]) -> list[Plotline]:
        """The smallest group of plotlines that must be searched together to decide `plotline`: itself
        plus everything it transitively `requires`. The group is closed -- no transition inside it reads
        a plotline outside it -- so the rest of the world cannot affect it and can be ignored. That is
        what keeps this tractable: in the martial-arts world, Fire reads nobody (5 states), Steam reads
        Fire and Water (50), and only Victory needs all four base arts (1250) -- never the 80,000 of the
        full product. A `requires` cycle between plotlines simply lands them in the same group."""
        group = {plotline}
        frontier = [plotline]
        while frontier:
            current = frontier.pop()
            for dependency in dependencies[current]:
                if dependency not in group:
                    group.add(dependency)
                    frontier.append(dependency)
        return [p for p in self.plotlines if p in group]  # stable order

    def _transition_enabled(self, transition: PlotTransition, plotline: Plotline, state: tuple,
                            position: dict[Plotline, int], character) -> bool:
        """Can `transition` fire in this state, for this character? `trigger_on_scenario` and
        `additional_conditions` are assumed satisfiable -- we only judge what we can actually decide: the
        character gate, the starting stage, and the `requires` gates (OR within a plotline, AND across
        plotlines, exactly as they compile)."""
        allowed = [c.characterId for c in _as_list(transition.characters)]
        if allowed and (character is None or character.characterId not in allowed):
            return False
        if state[position[plotline]] not in _as_list(transition.starting_stage):
            return False
        groups: dict[Plotline, set[PlotStage]] = {}
        for stage in transition.requires:
            groups.setdefault(self.stage_owner[stage], set()).add(stage)
        return all(state[position[owner]] in stages for owner, stages in groups.items())

    def _explore(self, cluster: list[Plotline],
                 character) -> tuple[set[PlotStage], set[PlotTransition], bool]:
        """Search every way one character can advance the plotlines in `cluster`, returning the stages
        they can reach, the transitions that can fire, and whether the search completed (False if it hit
        the state cap).

        A state is one current stage per plotline in the cluster -- the product, because a `requires`
        gate reads where the *other* plotlines stand, so a transition's availability is a property of the
        whole cluster, not of one plotline. Nothing ever forces a plotline to advance: it sits at its
        stage until one of its own transitions fires. That is what makes this a plain depth-first search
        over reachable tuples, and what lets a character hold one plotline still while advancing another
        to line up a synergy gate.

        A transition that ends the game for good (`end_game` with `can_continue` False) is recorded as
        firing, but its resulting state is never expanded -- nothing can advance after it."""
        position = {plotline: index for index, plotline in enumerate(cluster)}   # its place in a state
        start = tuple(self._compiled[plotline].initial_stage for plotline in cluster)
        seen_states = {start}
        reached_stages = set(start)
        fired_transitions: set[PlotTransition] = set()
        frontier = [start]
        while frontier:
            state = frontier.pop()
            for plotline in cluster:
                for transition in plotline.plot_transitions:
                    if not self._transition_enabled(transition, plotline, state, position, character):
                        continue
                    fired_transitions.add(transition)
                    reached_stages.add(transition.ending_stage)
                    if transition.end_game and not transition.can_continue:
                        continue
                    advanced = list(state)
                    advanced[position[plotline]] = transition.ending_stage
                    advanced = tuple(advanced)
                    if advanced not in seen_states:
                        if len(seen_states) >= _MAX_SEARCH_STATES:
                            return reached_stages, fired_transitions, False
                        seen_states.add(advanced)
                        frontier.append(advanced)
        return reached_stages, fired_transitions, True

    def _validate_reachability(self):
        """Check, for every character, that every stage can be reached and every transition can fire --
        searching each plotline against the cluster it actually depends on (see `_cluster`).

        Errors (dead content, always a bug): a stage no character can reach; a character-specific layer
        for a character who can never reach its stage; a transition that can never fire for a character
        it names, or for anyone at all. Warnings (often deliberate -- a character-gated branch is
        unreachable to everyone else by design): a stage some character cannot reach."""
        dependencies = self._plotline_dependencies()
        characters = self.world.possibleCharacters or [None]

        # (plotline, characterId) -> what that character can reach / fire in that plotline. A plotline
        # is 'undetermined' if its search hit the state cap; we then say nothing about it rather than
        # reporting errors we cannot stand behind.
        reached: dict[tuple[Plotline, str | None], set[PlotStage]] = {}
        fired: dict[tuple[Plotline, str | None], set[PlotTransition]] = {}
        undetermined: set[Plotline] = set()
        for plotline in self.plotlines:
            cluster = self._cluster(plotline, dependencies)
            for character in characters:
                key = (plotline, character.characterId if character is not None else None)
                reached[key], fired[key], complete = self._explore(cluster, character)
                if not complete:
                    undetermined.add(plotline)
        for plotline in (p for p in self.plotlines if p in undetermined):   # in a fixed order
            warnings.warn(
                f"Plotline {plotline.name!r} depends on too many other plotlines to search "
                f"({_MAX_SEARCH_STATES:,}+ possible states), so its reachability could not be fully "
                "determined. Its stages and transitions have not been checked.",
                PlotReachabilityWarning,
                stacklevel=2,
            )
            # The search is what normally reports an unreachable stage, and it did not run. A stage with
            # nothing transitioning into it that is not where the plot begins is unreachable on the
            # transitions alone, so say that much without searching.
            targeted = {transition.ending_stage for transition in plotline.plot_transitions}
            for stage in plotline.plot_stages:
                if stage not in targeted and stage is not self._compiled[plotline].initial_stage:
                    warnings.warn(
                        f"Stage {_stage_label(stage)} of plotline {plotline.name!r} has no transition "
                        "into it and is not where the plot begins, so nothing can ever reach it.",
                        PlotReachabilityWarning,
                        stacklevel=2,
                    )

        errors: list[str] = []
        for plotline in self.plotlines:
            if plotline in undetermined:
                continue
            for character in characters:
                key = (plotline, character.characterId if character is not None else None)
                who = f"Character {character.name!r}" if character is not None else "The player"
                for stage in plotline.plot_stages:
                    if stage in reached[key]:
                        continue
                    warnings.warn(
                        f"{who} can never reach stage {_stage_label(stage)} of plotline "
                        f"{plotline.name!r}.",
                        PlotReachabilityWarning,
                        stacklevel=2,
                    )
                    # ...and if we wrote content specifically for them there, it is dead.
                    for details in stage.character_specific_plot_details:
                        if _names_character(character, details.characters):
                            errors.append(
                                f"{who} has character-specific plot details at stage "
                                f"{_stage_label(stage)} of plotline {plotline.name!r}, but can never "
                                "reach that stage."
                            )
                for transition in plotline.plot_transitions:
                    if _names_character(character, transition.characters) and transition not in fired[key]:
                        errors.append(
                            f"Transition {transition.internal_id!r} of plotline {plotline.name!r} (into "
                            f"stage {_stage_label(transition.ending_stage)}) is restricted to "
                            f"{character.name!r} (among others), but can never fire for them: its "
                            "starting stage is out of reach, or its `requires` can never hold when they "
                            "are there."
                        )

            for stage in plotline.plot_stages:
                if not any(stage in reached[(plotline, c.characterId if c is not None else None)]
                           for c in characters):
                    errors.append(
                        f"Stage {_stage_label(stage)} of plotline {plotline.name!r} is unreachable: no "
                        "character can ever reach it."
                    )
            for transition in plotline.plot_transitions:
                if not any(transition in fired[(plotline, c.characterId if c is not None else None)]
                           for c in characters):
                    errors.append(
                        f"Transition {transition.internal_id!r} of plotline {plotline.name!r} (into stage "
                        f"{_stage_label(transition.ending_stage)}) can never fire: no character can ever "
                        "satisfy it."
                    )

        if errors:
            raise ValueError(
                "The plot has unreachable content:\n  - " + "\n  - ".join(errors)
            )

    def _assign_internal_ids(self, stages, transitions):
        """Assign a distinct internal_id to every stage and transition that doesn't already have one.
        Numbered in separate spaces within the plotline; the string form of the lowest unused positive
        integer. Caller-provided ids are kept; duplicates are an error. A stage's internal_id doubles
        as its plotline's stage-tracker value."""
        for items in (stages, transitions):
            provided = [item.internal_id for item in items if item.internal_id is not None]
            if len(set(provided)) != len(provided):
                raise ValueError("Duplicate internal_id among a plotline's stages or transitions.")
            used = set(provided)
            next_id = 1
            for item in items:
                if item.internal_id is None:
                    while str(next_id) in used:
                        next_id += 1
                    item.internal_id = str(next_id)
                    used.add(str(next_id))

    def _build_stage_details(self, plotline: Plotline, situations: _SituationSlotPool) -> iw.TrackedItem:
        """A debugging key for reading the plot's hidden state: each stage's internal id beside its
        description, then each transition's internal id, its start and end stages, and the situation
        slot it reads at each start, with the situation that slot holds there. Nothing ever updates it
        -- it holds this fixed value for the whole game.

        A slot is named as `$name`, not as a `<<$name>>` token, which could be swapped for the slot's
        current text."""
        lines = ["Stages:", *(_stage_label(stage) for stage in plotline.plot_stages), "Transitions:"]
        for transition in plotline.plot_transitions:
            branches = []
            for stage in _as_list(transition.starting_stage):
                branch = f"{stage.internal_id!r} -> {transition.ending_stage.internal_id!r}"
                if transition.trigger_on_scenario is not None:
                    slot = situations.slot_for(stage, transition.trigger_on_scenario)
                    branch += (f" on {slot.trigger.as_substitution(brackets=False)}"
                               f' = "{transition.trigger_on_scenario}"')
                branches.append(branch)
            line = f"{transition.internal_id!r}: {', '.join(branches)}"
            if transition.trigger_on_scenario is None:
                line += " (no situation)"
            lines.append(line)
        return iw.TrackedItem(
            name=f"{plotline.name} Stage Details",
            dataType=iw.TrackedItemDataType.TEXT,
            visibility=iw.TrackedItemVisibility.HIDDEN_BORING,
            initialValue="\n".join(lines),
        )

    def _tracked_item_effects(self, tracked_items: dict[iw.TrackedItem, str]) -> list[iw.TriggerEffect]:
        """One SET effect per tracked item, setting it to its value."""
        return [
            tools.set_tracked_item(tracked_item, value)
            for tracked_item, value in tracked_items.items()
        ]

    def _stage_layers(self, stage: PlotStage) -> list[PlotStageDetails]:
        """A stage's content layers in application order: the everyone-layer first (if any), then the
        character-specific ones -- which are therefore free to override it for their characters."""
        layers = [stage.plot_details] if stage.plot_details is not None else []
        return layers + stage.character_specific_plot_details

    def _content_effects(self, details: PlotStageDetails) -> list[iw.TriggerEffect]:
        """One content layer's effects: overwrite each instruction block with its text, set each
        tracked item to its value, then run the layer's extra effects."""
        return [
            iw.TriggerEffect(
                type=iw.EffectType.MODIFY_INSTRUCTION_BLOCK,
                data={"id": block.id, "content": content},
            )
            for block, content in details.instruction_blocks.items()
        ] + self._tracked_item_effects(details.tracked_items) + details.additional_effects

    def _character_conditions(self, details: PlotStageDetails) -> list[iw.TriggerCondition]:
        """The condition restricting a layer to its characters -- empty for the everyone-layer."""
        characters = _as_list(details.characters)
        if not characters:
            return []
        return [iw.TriggerCondition(
            type=iw.ConditionType.ON_CHARACTER,
            category="condition",
            data=[character.characterId for character in characters],
        )]

    def _layer_trigger_name(self, base: str, details: PlotStageDetails) -> str:
        """A layer's trigger name: the stage's name, plus the characters it is scoped to (if any)."""
        characters = _as_list(details.characters)
        if not characters:
            return base
        return f"{base} ({', '.join(character.name for character in characters)})"

    def _synergy_conditions(self, transition: PlotTransition) -> list[iw.TriggerCondition]:
        """Resolve `requires` into conditions on other plotlines' stage trackers. Required stages are
        grouped by their owning plotline: within a plotline they are OR'd (any listed stage qualifies);
        the per-plotline groups are then AND'd in with the rest of the transition's conditions."""
        groups: dict[Plotline, list[PlotStage]] = {}
        for stage in transition.requires:
            owner = self.stage_owner.get(stage)
            if owner is None:
                raise ValueError("A PlotTransition 'requires' a stage that is not in any plotline.")
            groups.setdefault(owner, []).append(stage)

        conditions = []
        for owner, stages in groups.items():
            matches = [self._compiled[owner].at_stage(stage) for stage in stages]
            if len(matches) == 1:
                conditions.append(matches[0])
            else:
                # Any of this plotline's listed stages satisfies the requirement.
                conditions.append(iw.TriggerCondition(
                    category="logic",
                    operator=iw.LogicOperator.OR,
                    data=matches,
                ))
        return conditions

    def _build_reset_trigger(self, change_tracker: iw.TrackedItem, name: str,
                             starts_turn: bool) -> iw.TriggerEvent:
        """Open a per-turn gate (set its change tracker to 0) every turn, before any other plot
        trigger. A non-start-of-game trigger needs at least one condition to fire, so we gate it on a
        trivially-true one: the built-in `turn_number` is always >= 1.

        The reset that `starts_turn` -- the first plot trigger of the turn -- also restarts the
        situation-encounter log. Only that one does: a later plotline's reset would wipe what the
        plotlines before it had already logged."""
        effects = [tools.set_tracked_item(change_tracker, "0")]
        if starts_turn:
            effects.append(tools.set_tracked_item(self.situation_encounters_tracker,
                                                  "Situations encountered this turn:"))
        # `turn_number` is an engine built-in, so it is named by a raw id rather than a TrackedItem.
        return iw.TriggerEvent(
            name=f"{name}: reset per-turn change gate",
            canTriggerMoreThanOnce=True,
            triggerConditions=[tools.tracked_item_is("turn_number", "1", iw.Inequality.AT_LEAST)],
            triggerEffects=effects,
        )

    def _build_encounter_triggers(self, compiled: _CompiledPlotline) -> list[iw.TriggerEvent]:
        """One debugging trigger per situation slot: whenever the AI has marked the slot's situation as
        happened, append the slot's number and the situation it was watching for to the
        situation-encounter log. Emitted before the stage triggers, which set every trigger back to 0
        and, on the turn a transition fires, point the slots at the next stage's situations -- after
        them, the log would record nothing, or the wrong situation."""
        return [
            iw.TriggerEvent(
                name=f"{compiled.plotline.name} Situation {slot.number}: log encounter",
                canTriggerMoreThanOnce=True,
                triggerConditions=[slot.happened()],
                triggerEffects=[tools.set_tracked_item(
                    self.situation_encounters_tracker,
                    f"\n{slot.number}: {slot.info.as_substitution()}",
                    iw.TrackedItemAction.ADD,
                )],
            )
            for slot in compiled.situations.slots
        ]

    def _build_start_triggers(self, compiled: _CompiledPlotline) -> list[iw.TriggerEvent]:
        """Set the stage tracker and apply the opening stage's content, before the first turn and on any
        later turn the plot is back at that stage. The first trigger runs for whichever character was
        chosen -- it carries the stage tracker, the everyone-layer's content, and points the situation
        slots at the opening stage's situations. Each character-specific layer then gets its own
        trigger, emitted after it so it can override the same blocks and items.

        Gated on being at the stage, exactly as every other stage's triggers are. Without that condition
        a mid-game firing would drag the plot back to its opening every turn; with it, a plot that loops
        round to where it began is served the same way it was on turn one.

        It never sets the slots' triggers back to 0. It is emitted before the transitions and fires
        mid-game whenever the plot is at its opening stage, so a reset here would wipe what the AI
        marked before the opening stage's transitions could read it. The stage triggers reset them
        instead, after the transitions."""
        stage = compiled.initial_stage
        base_effects = [
            tools.set_tracked_item(compiled.stage_tracker, str(stage.internal_id)),
        ] + compiled.situations.watch(stage)
        if stage.plot_details is not None:
            base_effects = self._content_effects(stage.plot_details) + base_effects

        name = f"{compiled.plotline.name}: start of game (stage {stage.internal_id})"
        triggers = [iw.TriggerEvent(
            name=name,
            triggerOnStartOfGame=True,
            triggerMidGame=True,
            canTriggerMoreThanOnce=True,
            triggerConditions=[compiled.at_stage(stage)],
            triggerEffects=base_effects,
        )]
        for details in stage.character_specific_plot_details:
            triggers.append(iw.TriggerEvent(
                name=self._layer_trigger_name(name, details),
                triggerOnStartOfGame=True,
                triggerMidGame=True,
                canTriggerMoreThanOnce=True,
                triggerConditions=[
                    compiled.at_stage(stage),
                    *self._character_conditions(details),
                ],
                triggerEffects=self._content_effects(details),
            ))
        return triggers

    def _build_transition_trigger(self, compiled: _CompiledPlotline,
                                  transition: PlotTransition) -> iw.TriggerEvent:
        """Build the trigger for a single transition: require this plotline's gate open and the plot at
        one of the starting stage(s) (plus the scenario, character, synergy `requires`, and any extra
        conditions), then claim the gate, advance the stage tracker, and run the transition's effects."""
        starting_stages = _as_list(transition.starting_stage)

        # Per starting stage: the plot is at that stage, and (if there's a scenario) the AI has marked the
        # slot watching for that scenario at that stage.
        branches = []
        for stage in starting_stages:
            branch = [compiled.at_stage(stage)]
            if transition.trigger_on_scenario is not None:
                branch.append(compiled.situations.slot_for(stage, transition.trigger_on_scenario).happened())
            branches.append(branch)

        if len(branches) == 1:
            starting_conditions = branches[0]
            advanced_logic = False
        else:
            starting_conditions = [iw.TriggerCondition(
                category="logic",
                operator=iw.LogicOperator.OR,
                data=[
                    branch[0] if len(branch) == 1 else iw.TriggerCondition(
                        category="logic", operator=iw.LogicOperator.AND, data=branch
                    )
                    for branch in branches
                ],
            )]
            advanced_logic = True

        and_conditions = [
            # Require this plotline's per-turn gate to be open.
            tools.tracked_item_is(compiled.change_tracker, "0"),
            *starting_conditions,
        ]
        if transition.characters:
            and_conditions.append(iw.TriggerCondition(
                type=iw.ConditionType.ON_CHARACTER,
                category="condition",
                data=[character.characterId for character in _as_list(transition.characters)],
            ))

        # Cross-plotline synergy gates, then caller-supplied extra conditions. Any logic group among
        # them (a synergy OR, or a user-built group) forces advancedLogic.
        synergy = self._synergy_conditions(transition)
        and_conditions.extend(synergy)
        and_conditions.extend(transition.additional_conditions)
        if any(condition.category == "logic" for condition in synergy + transition.additional_conditions):
            advanced_logic = True

        # A logic group is only valid under advancedLogic, where the engine expects a single root
        # group, so wrap the AND in one. Otherwise a flat, implicitly-AND'd list is enough.
        if advanced_logic:
            conditions = [iw.TriggerCondition(
                category="logic",
                operator=iw.LogicOperator.AND,
                data=and_conditions,
            )]
        else:
            conditions = and_conditions

        effects = [
            # Claim the per-turn gate so no later transition in this plotline advances this turn.
            tools.set_tracked_item(compiled.change_tracker, "1"),
            # Advance the stage tracker to this transition's ending stage.
            tools.set_tracked_item(compiled.stage_tracker, str(transition.ending_stage.internal_id)),
            # Set once, here, rather than every turn like a stage's tracked items.
            *self._tracked_item_effects(transition.tracked_items),
        ]
        if transition.transition_event is not None:
            effects.append(iw.TriggerEffect(type=iw.EffectType.TELL_AI, data=transition.transition_event))
        if transition.show_message is not None:
            effects.append(iw.TriggerEffect(type=iw.EffectType.SHOW_MESSAGE, data=transition.show_message))
        if transition.end_game:
            effects.append(iw.TriggerEffect(type=iw.EffectType.ENDS_GAME, data=transition.can_continue))
        effects.extend(transition.additional_effects)

        return iw.TriggerEvent(
            name=f"{compiled.plotline.name} Transition {transition.internal_id}",
            canTriggerMoreThanOnce=True,
            advancedLogic=advanced_logic or None,
            triggerConditions=conditions,
            triggerEffects=effects,
        )

    def _build_stage_triggers(self, compiled: _CompiledPlotline, stage: PlotStage) -> list[iw.TriggerEvent]:
        """Build the triggers for a single stage: whenever the tracker reaches the stage's id, apply its
        content. Not gated on the change tracker, so they fire the same turn a transition arrives. The
        first trigger carries the everyone-layer's content, points the situation slots at the stage's
        situations, and sets every slot's trigger back to 0; each character-specific layer follows,
        adding a character condition so it overrides the same blocks and items for its characters only.

        That reset is why the stage triggers come last: by the time they run, the encounter log and the
        transitions have read whatever the AI marked."""
        base_effects = compiled.situations.watch(stage) + compiled.situations.reset()
        if stage.plot_details is not None:
            base_effects = self._content_effects(stage.plot_details) + base_effects

        name = f"{compiled.plotline.name} Stage {stage.internal_id}"
        triggers = [iw.TriggerEvent(
            name=name,
            canTriggerMoreThanOnce=True,
            triggerConditions=[compiled.at_stage(stage)],
            triggerEffects=base_effects,
        )]
        for details in stage.character_specific_plot_details:
            triggers.append(iw.TriggerEvent(
                name=self._layer_trigger_name(name, details),
                canTriggerMoreThanOnce=True,
                triggerConditions=[
                    compiled.at_stage(stage),
                    *self._character_conditions(details),
                ],
                triggerEffects=self._content_effects(details),
            ))
        return triggers

    def run(self) -> None:
        """Add every plotline's tracked items and triggers to the input world, in place.

        Within a plotline, triggers are evaluated top-to-bottom, once per turn, so order is
        load-bearing: reset (opens the gate) -> situation logging -> start/transitions (advance) ->
        stage triggers (apply content, then set the situation triggers back to 0). The logging and the
        transitions read the situation triggers, so their reset must come after both -- which is why it
        is in the stage triggers, and never in the start trigger. Plotlines are emitted in order; with a
        shared gate there is one reset up front."""
        # Add the trackers. One already in the world (a tracker you supplied and added yourself) is the
        # item the engine reads, so it takes the initial value resolved onto our copy -- for a stage
        # tracker, the opening stage (see _compile_plotline). Left as it was, the plot would start nowhere.
        trackers = [self.situation_encounters_tracker]
        if self.shared_gate:
            trackers.append(self.shared_change_tracker)
        for compiled in self._compiled.values():
            trackers.append(compiled.stage_tracker)
            trackers.append(compiled.stage_details)
            if not self.shared_gate:
                trackers.append(compiled.change_tracker)
            for slot in compiled.situations.slots:
                trackers.extend([slot.info, slot.trigger])
        for tracker in trackers:
            existing = next((item for item in self.world.trackedItems if item.id == tracker.id), None)
            if existing is None:
                self.world.trackedItems.append(tracker)
            else:
                existing.initialValue = tracker.initialValue

        triggers = []
        if self.shared_gate:
            triggers.append(self._build_reset_trigger(self.shared_change_tracker, "Plot", starts_turn=True))
        for compiled in self._compiled.values():
            plotline = compiled.plotline
            if not self.shared_gate:
                triggers.append(self._build_reset_trigger(compiled.change_tracker, plotline.name,
                                                          starts_turn=plotline is self.plotlines[0]))
            triggers.extend(self._build_encounter_triggers(compiled))
            triggers.extend(self._build_start_triggers(compiled))
            for transition in plotline.plot_transitions:
                triggers.append(self._build_transition_trigger(compiled, transition))
            for stage in plotline.plot_stages:
                triggers.extend(self._build_stage_triggers(compiled, stage))
        self.world.triggerEvents.extend(triggers)


def add_plots(world: iw.World, plotlines: list[Plotline], shared_gate: bool = False) -> None:
    """Build all the given plotlines into `world`, in place: the tracked items and triggers they compile
    to are added to the world you pass in. The plotlines (and their stages/transitions) are deep-copied,
    so nothing you pass in as a plotline is modified -- but the world itself is. `shared_gate` controls
    the per-turn mutex (see PlotlineHandler)."""
    PlotlineHandler(world, plotlines, shared_gate=shared_gate).run()


def add_single_plot(world: iw.World, plot_stages: list[PlotStage],
                    plot_transitions: list[PlotTransition],
                    starting_stage: PlotStage | None = None) -> None:
    """Single-plotline convenience: build one plotline named "Plot" and add it to `world`, in place. For
    a custom name or trackers, call add_plots with an explicit Plotline (see add_plots). `starting_stage`
    says where the plot begins; left out, it is deduced from the transitions (see Plotline)."""
    add_plots(world, [Plotline("Plot", plot_stages, plot_transitions, starting_stage=starting_stage)])
