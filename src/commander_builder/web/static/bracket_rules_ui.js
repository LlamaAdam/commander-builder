// Commander-bracket rule rendering: Game Changer categories + the
// declared bracket's breaches.
//
// WHY A SIBLING FILE (2026-12-19): WotC's Commander Brackets Beta Update
// of 2026-12-14 sorted every Game Changer into one of five categories
// and made one of them — Permanent Fast Mana — a bracket rule (none in
// Bracket 3, at most three in Bracket 4). The Game Changers modal and
// the legality banner in app.js both need to show that, and app.js is
// already far over the module ceiling, so the rendering lives here and
// app.js only calls it. Loaded via index.html BEFORE app.js; shares
// window globals, so ``el`` (defined in app.js) resolves at render time.
//
// The server is the single source of the rules (``bracket_rules.py``):
// nothing here encodes a cap. This file only formats what
// /api/game_changers (``categories``), /api/deck_audit
// (``game_changer_categories``, ``bracket_warnings``) and the dashboard
// payload (``legality.*``) already carry.
//
// Exposes:
//   gameChangersBlurb(count)              — the modal's one-paragraph rule
//                                           summary.
//   gameChangerItem(name, categories)     — <li> "Name — Category", fast
//                                           mana marked.
//   renderGameChangersByCategory(cards, categories)
//                                         — the full list grouped under
//                                           category headings.
//   renderBracketWarnings(warnings)       — <ul> of by-name breaches, or
//                                           null when there are none.
//   gameChangerPillTitle(legality)        — tooltip text for the banner
//                                           pill: one "Name — Category"
//                                           per line.

const GC_FAST_MANA = "Permanent Fast Mana";
// WotC's page order; anything the server could not categorise sorts last.
const GC_CATEGORY_ORDER = [
  "Disruption", "Tutors", "Resource Advantage", GC_FAST_MANA, "Combo Pieces",
];

function gameChangersBlurb(count) {
  return `Wizards' Game Changers list — ${count} cards, in five ` +
    "categories. Since the 2026-12-14 update: Brackets 1–2 allow none; " +
    "Bracket 3 (Clash) up to three, none of them Permanent Fast Mana; " +
    "Bracket 4 (High-Power) up to six, at most three Permanent Fast " +
    "Mana; Bracket 5 (Unlimited) has no limit. Sol Ring is not on the " +
    "list.";
}

function gameChangerItem(name, categories) {
  const category = (categories || {})[name] || null;
  const li = el("li", {}, name);
  if (category) {
    li.appendChild(el(
      "span",
      {
        class: category === GC_FAST_MANA ? "pill warn" : "pill",
        style: "margin-left:6px;font-size:11px;",
        "data-gc-category": category,
      },
      category,
    ));
  }
  return li;
}

function renderGameChangersByCategory(cards, categories) {
  const wrap = el("div", { class: "gc-by-category" });
  const groups = new Map();
  for (const name of cards || []) {
    const category = (categories || {})[name] || "Uncategorised";
    if (!groups.has(category)) groups.set(category, []);
    groups.get(category).push(name);
  }
  const order = [...groups.keys()].sort((a, b) => {
    const ia = GC_CATEGORY_ORDER.indexOf(a);
    const ib = GC_CATEGORY_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
  for (const category of order) {
    const names = groups.get(category);
    wrap.appendChild(el(
      "p",
      { style: "font-weight:600;margin:8px 0 2px;", "data-gc-group": category },
      `${category} (${names.length})`,
    ));
    const ul = el("ul");
    for (const name of names) ul.appendChild(el("li", {}, name));
    wrap.appendChild(ul);
  }
  return wrap;
}

function renderBracketWarnings(warnings) {
  if (!warnings || !warnings.length) return null;
  const ul = el("ul", { class: "bracket-warnings" });
  for (const w of warnings) {
    ul.appendChild(el("li", {}, el("span", { class: "pill bad" }, w)));
  }
  return ul;
}

function gameChangerPillTitle(legality) {
  const categories = (legality && legality.game_changer_categories) || {};
  return ((legality && legality.in_deck_game_changers) || [])
    .map((name) => (categories[name] ? `${name} — ${categories[name]}` : name))
    .join("\n");
}
