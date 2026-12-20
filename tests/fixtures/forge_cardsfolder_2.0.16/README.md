# Provenance

Four card scripts copied byte-for-byte from upstream Forge
(<https://github.com/Card-Forge/forge>, tag `forge-2.0.16`, directory
`forge-gui/res/cardsfolder/`), 2026-12-19. Forge is GPL-3.0; these files
keep that licence. They are here so `flow_report.read_ai_hints` is tested
against the real script format (`AI:RemoveDeck:All` / `:Random`) instead of
an invented one. Layout mirrors upstream: `<first letter>/<slug>.txt`.
