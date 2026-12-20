# What Forge's AI does with Populate and Halo Fountain (2026-12-19)

> **Update 2026-12-20.** The sections below are the stock AI as found on
> 2026-12-19 and still describe it. Since then the patched build carries
> switchable AI fixes (`forge-patches/0004`-`0006`, off by default), each
> measured in real games; see "2026-12-20: what was fixed, what was not"
> at the end and `forge-patches/README.md` for the numbers. The sentence
> "no AI patch ships with this change" was true on the 19th only.

Scope: upstream Forge `forge-2.0.16`, read from source and checked against
real games run with the patched build (see `forge-patches/`). The question
was whether sim results for a Trostani, Selesnya's Voice deck can be
trusted on two mechanics the deck leans on. Short answer: both are used by
the AI, neither is used as a person would, and no AI patch ships with this
change. Nothing here promises a better AI.

## Populate (`CopyPermanentAi`)

Card script: `A:AB$ CopyPermanent | Cost$ 1 G W T | Populate$ True`.
`CopyPermanentEffect.buildSpellAbility` turns `Populate$ True` into
`Choices$ Creature.token+YouCtrl`.

- **Does it activate Trostani?** Yes. `CopyPermanentAi.checkApiLogic` falls
  through to `doTriggerNoCost`; in the `Choices` branch it activates when
  at least one of its own non-legendary creature tokens exists and declines
  (`MissingNeededCards`) when none does. Observed: 14 activations of
  Trostani across 8 four-player games of the owner's list, against 8 casts
  of the commander.
- **Which token does it copy?** `chooseSingleCard` narrows to non-legendary
  tokens and takes `ComputerUtilCard.getBestAI`, which for creatures is the
  highest `evaluateCreature` score: the biggest body with the most
  keywords. In the games above the life gained from Trostani's own trigger
  after each populate was 4 or 5, i.e. it copied the 4/4 and 5-toughness
  tokens, not 1/1s.
- **What it gets wrong.** The choice is a static creature rating. It does
  not prefer a token with an enters or leaves trigger, does not consider
  that a legendary token cannot be usefully copied by a *different* effect
  later, and never holds the activation for an opponent's end step. It
  also taps Trostani for it whenever mana is left, without weighing a
  block. The `confirmAction` override in the class is a stub
  (`//TODO: add logic here; return true`).

Verdict: adequate. Populate results from sims are usable; the AI will be
slightly greedy (largest body) where a person might copy a utility token.

## Halo Fountain (`untapYType` costs)

Card script: three abilities whose costs are
`untapYType<N/Creature.YouCtrl/creature>` (untap N tapped creatures):
`W, T, untap 1` makes a Citizen; `WW, T, untap 2` draws; `WWWWW, T,
untap 15` wins the game.

- **Paying the cost.** `AiCostDecision.visit(CostUntapType)` calls
  `ComputerUtil.chooseUntapType`, which lists the creatures that can untap
  (so: currently tapped ones), sorts by power descending and takes the
  first N. The cost is payable only while N creatures are tapped, which in
  practice means after the AI attacked or tapped mana creatures.
- **Token mode** goes through `TokenAi.checkPhaseRestrictions`. For a
  token without haste on an ability that is not sorcery-speed it returns
  false during the AI's whole own turn and before attackers are declared
  on other turns. It therefore fires only in an opponent's combat, when
  the AI still has creatures tapped from its own last attack and one white
  mana open.
- **Draw mode** goes through `DrawAi`, which is happy in the second main
  phase, exactly when attackers are tapped.
- **Win mode** is `GameWinAi`: always yes when payable. The AI never plans
  toward fifteen tapped creatures, so it fires only by accident.

Measured in a constructed test (two copies of a mono-white list with 12
Halo Fountain, 3 games, same build): 27 casts, 20 activations — 17 draws,
all in the AI's own postcombat main phase, and 3 tokens, all in an
opponent's declare-attackers step. No win activation. In 8 four-player
games of the owner's 100-card list the single Halo Fountain was never
drawn, so those games say nothing about it either way.

What it gets wrong: it treats the untap as a cost only. It does not attack
*in order to* untap (pseudo-vigilance), does not prefer untapping a mana
creature to net mana, almost never uses the cheap token mode on its own
turn where Trostani would turn each Citizen into life, and cannot aim at
the win condition.

Verdict: used, but at a fraction of its value in this deck. Discount sim
results for Halo Fountain; the card table in `commander-flow` shows per
game whether it was drawn, cast and how often it was activated.

## AI-struggle markers

The project's `log_parser` counts lines of the form `default implementation
of confirmAction is used by <card>`. Two facts about Forge 2.0.16:

1. The line now reads `Warning: default (ie. inherited from base class)
   implementation of confirmAction is used by <card> for <AI class>.` The
   existing pattern requires the words `default implementation` to be
   adjacent, so it does not match.
2. The line is written to **stderr**. `forge_runner` keeps stdout and
   stderr apart and the parsers read stdout, so the count has been zero
   regardless of wording.

Counts from 8 real four-player games (stderr): Muxus, Goblin Grandee 3,
Trostani, Selesnya's Voice 2, Ezuri, Renegade Leader 2 — every one from
`PermanentCreatureAi`, i.e. the yes/no asked when a commander would change
zone, answered by the base-class default. No other card of the owner's
list produced a marker. The marker is therefore a weak signal: it flags
"an AI class without a `confirmAction` override was asked something", not
"the AI played this card badly". `commander-flow` reads it with a pattern
that accepts both wordings and shows it per card; feed it stderr as well
as stdout to get non-zero counts.

A stronger static signal is in the card scripts themselves:
`AI:RemoveDeck:All` (upstream says the AI cannot play the card) and
`AI:RemoveDeck:Random` (keep it out of AI-built decks). For the owner's
list at this tag: Phyrexian Processor is `All`; Farseek, Omnipresence,
Second Harvest and Yavimaya, Cradle of Growth are `Random`.
`commander-flow --deck-file ... --forge-res ...` lists them.

## Scoped plan of 2026-12-19 (superseded, kept for the record)

Each item is a contained change to one AI class, to be carried as a further
patch in `forge-patches/` and judged by `-a` profile-versus-profile runs
(upstream's `sim -a` flag pits AI profiles against each other), not by eye.

1. `TokenAi.checkPhaseRestrictions`: when the cost contains a
   `CostUntapType`, allow activation in the AI's own second main phase.
   About 5 lines. Risk: it spends white mana the AI would otherwise hold;
   measure with a Fountain-heavy list first.
2. `ComputerUtil.chooseUntapType`: prefer creatures with a mana ability,
   then by power. About 10 lines. Low risk.
3. `CopyPermanentAi.chooseSingleCard` for `Populate`: add a bonus for
   tokens with triggered abilities before falling back to `getBestAI`.
   About 15 lines; needs a definition of "useful trigger" to avoid copying
   drawbacks.
4. Not worth attempting as a patch: planning toward Halo Fountain's win
   mode, or holding populate for an end step. Both need lookahead the
   heuristic AI does not have.

Until any of these is built and measured, treat the per-card table as the
way to discount: a card the AI never cast, or cast and never activated,
contributed nothing to that sim's win rate.

## 2026-12-20: what was fixed, what was not

The scoped plan of 2026-12-19 (four items) was written before the AI's
reasons could be seen. Patch `0003` logs the AI's verdict on every play it
considers, and the verdicts changed the picture: the AI was not refusing
the deck's cards. It orders plays by mana cost, highest first, approves
them one at a time, and holds permanents for the second main phase, so a
four-mana doubler or commander was answered `CantAfford` after something
dearer took the mana. The fixes that shipped follow from that; three of
the four planned items did not survive measurement or were never the
problem.

| 2026-12-19 plan item | Outcome |
|---|---|
| 1. Token ability with an untap cost in the AI's own second main phase | Built, measured and dropped, twice. For untap costs only, it moved the activation from the opponent's combat to the AI's turn without adding any (22 token activations against 20 in 20 two-deck games). As a general rule for every token-making ability it did nothing for Halo Fountain in the owner's deck either (12 activations in 48 games with stock decisions, 11 with the rule). It did matter for Phyrexian Processor, so that part lives on inside `paylife`. |
| 2. `chooseUntapType`: prefer mana creatures | Not built. No game data pointed at it. |
| 3. Populate: prefer tokens with triggers | Not built. Populate choices were adequate (see above); the problem found was elsewhere. |
| 4. Planning toward Halo Fountain's win mode; holding populate for an end step | Still not attempted, for the reason given then. The win mode fired by accident in 2 of 20 two-deck games. |

What shipped instead (all behind `-Dcb.ai`, see `forge-patches/README.md`):
`engines` (doublers first), `commander` (commander first) and `paylife`
(Phyrexian Processor and its like get a life amount, are no longer
skipped, and are used in the AI's own second main phase).

Two further things were tried and dropped, both worth knowing for anyone
who picks this up:

- **Holding populate for the second main phase** raised the spells cast
  per turn but cut Trostani's populate activations from 53 to 11 in 48
  games. The stock AI activates populate early in its turn and often; with
  the hold, the mana was spent before the ability was asked. Populate
  results from sims therefore still come from the stock timing: frequent,
  greedy, on the largest token.
- **Ranking lasting artifacts and enchantments above bodies of the same
  cost** did not raise their cast rate.

Halo Fountain after the fixes: unchanged. It is still cast late when the
hand holds dearer spells (a three-drop under "highest cost first"), its
token mode still fires in an opponent's combat when a white mana is left,
and its draw mode after the AI's own attack. Discount sim results for the
card as before; the per-card table of `commander-flow` shows per run
whether it was drawn, cast and used, and the new verdict section shows
why not.
