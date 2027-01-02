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
