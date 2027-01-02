# Provenance

Seven card scripts copied byte-for-byte on 2027-01-01 from the vendored
Forge install's `res/cardsfolder/cardsfolder.zip` (Forge 2.0.12,
<https://github.com/Card-Forge/forge>; entries `a/armageddon.txt`,
`a/abrupt_decay.txt`, `f/flame_rift.txt`, `s/supreme_verdict.txt`,
`c/cloudshift.txt`, `w/wrath_of_god.txt`, `c/counterspell.txt`). Forge is
GPL-3.0; these files keep that licence.

They are here so `interaction.forge_categories` is tested against real
scripts: a "can't be countered" replacement effect is not a counterspell,
"destroy all lands" and damage to players only are not board wipes, and a
flicker of your own creature is not removal.

Two more scripts were copied byte-for-byte on 2027-01-01 from the vendored
Forge source checkout (`vendor/forge-src/forge-gui/res/cardsfolder`,
entries `e/eldrazi_displacer.txt` and `s/swords_to_plowshares.txt`; same
project, same licence). They pin that an exile whose own follow-up returns
the card to the battlefield (Eldrazi Displacer) is a flicker and not
removal, while an exile with any other follow-up (Swords to Plowshares'
life gain) stays removal.
