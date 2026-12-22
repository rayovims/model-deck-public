---
name: Model Deck
description: A slate black bench instrument in the hand, where every live number reads off a real dial and the chat is the front panel.
colors:
  canvas: "#0E1114"
  panel: "#14171B"
  raised: "#20252B"
  selection: "#2E353C"
  sheet: "#14171B"
  sheet-panel: "#20252B"
  hole: "#0A0C0E"
  hairline: "#2E353C"
  tick: "#6B747D"
  legend: "#F2F4F5"
  lit-cell: "#CFD4D9"
  legend-soft: "#CFD4D9"
  muted: "#A1A9B1"
  faint: "#858E97"
  signal: "#F2F4F5"
  on-signal: "#14171B"
  glass: "rgba(107,116,125,0.26) over the system blur"
  glass-border: "rgba(255,255,255,0.10)"
  ready: "#A9CEB4"
  warn: "#DFC17A"
  error: "#F39898"
  brand: "#FF705E"
typography:
  wordmark:
    fontFamily: "Space Grotesk"
    fontSize: "22pt"
    fontWeight: 600
  figure-hero:
    fontFamily: "Space Mono"
    fontSize: "64pt"
    fontWeight: 700
    letterSpacing: "-0.03em"
  figure-strip:
    fontFamily: "Space Mono"
    fontSize: "20pt"
    fontWeight: 700
  figure-row:
    fontFamily: "Space Mono"
    fontSize: "12pt"
    fontWeight: 400
  reading:
    fontFamily: "Space Mono"
    fontSize: "12pt"
    fontWeight: 400
  printed-label:
    fontFamily: "Space Mono"
    fontSize: "10pt"
    fontWeight: 400
    letterSpacing: "0.04em"
    textTransform: "uppercase"
  title:
    fontFamily: "Space Grotesk"
    fontSize: "17pt"
    fontWeight: 600
  row-title:
    fontFamily: "Space Grotesk"
    fontSize: "16pt"
    fontWeight: 600
  heading:
    fontFamily: "Space Grotesk"
    fontSize: "15pt"
    fontWeight: 600
  body:
    fontFamily: "Space Grotesk"
    fontSize: "17pt"
    fontWeight: 400
    lineHeight: "24pt"
  control:
    fontFamily: "Space Grotesk"
    fontSize: "15pt"
    fontWeight: 600
  detail:
    fontFamily: "Space Grotesk"
    fontSize: "13pt"
    fontWeight: 400
  stop-label:
    fontFamily: "Space Grotesk"
    fontSize: "11pt"
    fontWeight: 400
rounded:
  group: "18pt"
  strip: "16pt"
  composer: "26pt"
  search: "24pt"
  sheet: "38pt"
  bubble: "20pt"
  bubble-tail: "6pt"
  key: "9999pt"
spacing:
  hairline: "1pt"
  inset: "4pt"
  tight: "6pt"
  step: "8pt"
  row: "12pt"
  card: "14pt"
  gutter: "16pt"
  section: "22pt"
  chrome-gap: "10pt"
components:
  glass-circle:
    backgroundColor: "{colors.glass}"
    border: "0.5pt {colors.glass-border}"
    rounded: "{rounded.key}"
    height: "44pt"
    width: "44pt"
  title-pill:
    backgroundColor: "{colors.glass}"
    border: "0.5pt {colors.glass-border}"
    rounded: "{rounded.key}"
    height: "44pt"
    padding: "0 18pt"
  telemetry-strip:
    backgroundColor: "{colors.panel}"
    border: "0.5pt {colors.hairline}"
    rounded: "{rounded.strip}"
    height: "52pt"
  key:
    backgroundColor: "{colors.signal}"
    textColor: "{colors.on-signal}"
    rounded: "{rounded.key}"
    height: "44pt"
    width: "44pt"
  key-disabled:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.muted}"
  pill-primary:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.signal}"
    typography: "{typography.control}"
    rounded: "{rounded.key}"
    padding: "0 14pt"
    height: "36pt"
  pill-quiet:
    textColor: "{colors.legend}"
  pill-destructive:
    textColor: "{colors.error}"
  prominent:
    backgroundColor: "{colors.signal}"
    textColor: "{colors.on-signal}"
    typography: "{typography.title}"
    rounded: "{rounded.key}"
    height: "52pt"
  composer:
    backgroundColor: "{colors.glass}"
    border: "0.5pt {colors.glass-border}"
    rounded: "{rounded.composer}"
    padding: "4pt"
  group:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.group}"
  row:
    typography: "{typography.row-title}"
    padding: "12pt 16pt"
    height: "44pt"
  tile:
    backgroundColor: "{colors.sheet-panel}"
    rounded: "{rounded.group}"
    padding: "14pt 16pt"
    height: "96pt"
  bubble-own:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.legend}"
    typography: "{typography.body}"
    rounded: "{rounded.bubble}"
    padding: "11pt 16pt"
  segments:
    backgroundColor: "{colors.panel}"
    selected: "{colors.selection}"
    rounded: "{rounded.key}"
    padding: "3pt"
---

# Design System: Model Deck

## Overview

**Creative North Star: "The Bench Instrument, in the hand"**

Model Deck is a measuring appliance that happens to hold a conversation, and on the phone the conversation is its front panel. The body is slate black; the panels are one step lighter; the legends are off-white; and what is alive or pressed takes that same off-white, as a filled shape or a heavier weight. The chrome floats over the content on glass, the way instruments sit proud of a bench, and there is no tab bar: a hamburger opens one sheet that holds every other destination with a live reading, and the conversations.

Two faces carry everything. Space Grotesk reads: titles, rows, prose, controls. Space Mono measures: every figure, reading, size, percentage, timestamp and the four printed labels on the chat's instrument strip. A reading the fleet did not measure prints as "—" rather than a guess.

This is the design from the Model Deck native design (2026-09-18): the 1a chat layout, carried to every screen, in the slate palette the web client shares since December 2026. Where this file and the code disagree, the code is right and this file is stale.

**Key Characteristics:**

- Three flat grounds (canvas, panel, raised) and a selection step; depth is tone, never shadow
- Glass only where the chrome floats: the menu, the title pill, the actions and the composer
- Off-white for live marks, the round key and action labels; coral only in the logo
- Space Grotesk for what reads, Space Mono for what is measured, at three weights each
- State carried by the form of a mark, and by the breathing dot while something answers
- The app ships its two font files; the system face appears nowhere

## Colors

### Primary

- **Signal** (`{colors.signal}`): The accent, the same off-white as the legend, so an action stands out by its fill, its capsule or its weight. It is the breathing dot while a reply, request or task runs, the live TOK/S figure's trace, the needle on the Activity dial, the round Send/Stop/Queue key, the label on a primary pill (Chat, Load, Wake up, Download, Search), the answering mark on a model track, the index tick on a live meter, the selected radio, the GPU bar, and the system tint on controls. Never a heading, never a border, never a wash.
- **On Signal** (`{colors.on-signal}`): The canvas reused as ink on signal, for the key's glyph and the prominent button's label.

### Secondary

- **Brand** (`{colors.brand}`): The coral of the logo mark and the app icon. Never a control, a state, a figure or a rule.
- **Ready** (`{colors.ready}`), **Warn** (`{colors.warn}`), **Error** (`{colors.error}`): Real states only. Error is also the rate of a rejected request in the Requests list and the label on a destructive pill.

### Neutral

- **Canvas** (`{colors.canvas}`): Every screen's ground and the chrome's fade.
- **Panel** (`{colors.panel}`): Groups, cards, the instrument strip, the search capsule, the segmented track.
- **Raised** (`{colors.raised}`): The owner's bubble, pills, the menu sheet's round controls, the disabled key.
- **Selection** (`{colors.selection}`): The open conversation's row, the chosen segment, a pressed row.
- **Sheet** and **Sheet panel** (`{colors.sheet}`, `{colors.sheet-panel}`): The menu sheet and the tiles and conversation group that sit on it.
- **Hole** (`{colors.hole}`): An unlit grille cell and an empty meter track.
- **Hairline** (`{colors.hairline}`): Row dividers, the strip's cell rules and its border, the search capsule's border.
- **Tick** (`{colors.tick}`): Scale ticks, the model track and its stops.
- **Legend**, **Lit cell**, **Legend soft**, **Muted**, **Faint**: Primary text; a lit grille cell; secondary emphasis; labels, secondary text and every printed label; tertiary text on the canvas only.
- **Glass** (`{colors.glass}`): A neutral tint over the system's thin material, with a 0.5pt border at 10% white and a light on the top-left edge at 12% white.

### Named Rules

**The Red Rule.** Screenshot any screen and find every red pixel: each one must be the logo, an error or a destructive action. Coral stays in the logo, and an error is the paler `{colors.error}` with a symbol or a sentence beside it, so the two are never mistaken for each other.

**The Achromatic Reading Rule.** Readings stay on the neutral ramp: the figure in legend, its word in muted. A figure is legend while it is live and muted once it is the last one measured.

**The Real State Rule.** Ready, warn and error appear only for a state the server reported.

**The Glass Rule.** Glass is for what floats over content: the menu button, the title pill, the chrome's actions and the composer. Nothing that sits in the content is glass. From iOS 26 it is the system's Liquid Glass under the neutral tint; before that, the drawn blur, tint and edge light.

## Typography

**Reading Face:** Space Grotesk, Regular 400, Medium 500, SemiBold 600 (SIL OFL, `Sources/App/Fonts`)
**Measuring Face:** Space Mono, Regular 400, Bold 700 (SIL OFL)

**Character:** Grotesk gives the app its voice: round, slightly technical, at 16 and 17 for what is read and 13 for what supports it. Mono gives every number the look of a printed legend, so a reading is recognised before it is read. Both scale with Dynamic Type from the system sizes (`Font.custom(_:size:relativeTo:)`), and the strip's four labels stay 10pt-relative so they never outgrow their cells.

### Hierarchy

- **Wordmark** (Grotesk 600, 22pt): the app name (`Brand.name`, "Model Deck" unless `APP_DISPLAY_NAME` says otherwise) at the top of the menu sheet. Nowhere else.
- **Figure, hero** (Mono 700, 64pt, tracking -0.03em): The one dominant rate on Activity.
- **Figure, strip** (Mono 700, 20pt): TOK/S on the chat's instrument strip; the other three cells at Mono 400, 16pt.
- **Figure, row** (Mono 400, 12pt): A rate in a reply footer, a list row or a tile, its unit muted beside it.
- **Reading** (Mono 400, 12pt): Memory figures, sizes, percentages, timestamps, "1:08 PM", "now", "Thu".
- **Printed label** (Mono 400, 10pt, tracked 0.04em, uppercase): TOK/S, WATTS, TEMP, GPU on the strip only.
- **Title** (Grotesk 600, 17pt): A loaded model's name, the prominent button, a pushed screen's title.
- **Row title** (Grotesk 600, 16pt): Every list row, tile and title pill.
- **Heading** (Grotesk 600, 15pt): A section's name, with a muted 13pt detail on the same baseline.
- **Body** (Grotesk 400, 17pt, 24pt line): Messages and replies.
- **Control** (Grotesk 600, 15pt): Pill labels; the segmented control at 500, 14pt.
- **Detail** (Grotesk 400, 13pt): The line under a row title, footnotes, the composer note.
- **Stop label** (Grotesk 400, 11pt): The model track's four stops.

### Named Rules

**The Two Faces Rule.** If it is measured, it is Mono; if it is read, it is Grotesk. Never a system font, never a third family.

**The Em Dash Rule.** A missing reading prints as "—" in muted at the figure's own size.

**The Mixed Line Rule.** A line that joins readings with words ("1.39 TB free on Spark 1", "0 of 4 busy") sets its figures and units in Mono and its words in Grotesk through `ReadingLine`, so a sentence never runs in the measuring face.

**The Dot Rule.** Mono meta lines join readings with " · " as the mock prints them ("GPU 82% · 138 W · 51 °C", "1 loaded · 7 on disk"). Prose, titles and Grotesk detail lines use words and commas.

## Layout

A 16pt gutter over the canvas. On a phone every destination is one scrolling column under its chrome: the chrome floats over the content on a canvas fade (solid over the status bar, clear by 28pt below the chrome), and the content scrolls up beneath it. Section headings sit 4pt inside the gutter so they align with the text in the group below.

The chrome is one row: the menu button at the leading edge, the title pill between, up to two glass circles at the trailing edge, all 44pt. Chat carries the instrument strip 10pt under that row. At rest the strip is one 36pt line of readings; it opens to its cells while a reply runs. Under the accessibility sizes the open strip becomes two rows of two cells, the title pill stops growing at the largest standard size, and rows, including the menu's destinations, stack their trailing content.

The menu sheet opens to the full height: a grabber, the wordmark with the connection line and two raised circles (connection settings, close), one sheet-panel group of destination rows (Tasks, Library, Machines, Discover, Activity), each with its live reading at the trailing edge; then the conversations as one group with the open one on the selection ground; and New conversation as the prominent button over a fade at the foot.

**Two panes.** From 640pt wide and 500pt tall (`PaneLayout`), the list stands beside what it opened: conversations beside the thread, profiles beside the model, machines, tasks, results and requests the same way, and Create's form beside its results. The menu is then the list pane on Chat, and Back in any other list returns to it. An open iPhone Duo divides at its crease and draws nothing inside it; an iPad gives the list 46% of the width, between 320 and 380pt. Held half folded with the crease across, the opened thing stands above it and the list below. What is open, the drafts and the reading places live in the store (`OpenDetails`), so a fold or a turn keeps them.

**The side band.** A Duo keeps a band at its trailing edge for the clock and camera. On the closed screen the menu button and the screen's actions stand in that band under the clock, and the title pill takes the leading edge. Content never enters the band.

Width is capped per surface so a reading stays a reading on iPad: the chat thread and composer at 760, the destinations at 760, Activity at 720, detail and settings screens at 700.

### Named Rules

**The Floating Chrome Rule.** No destination root shows a navigation bar. Pushed screens and sheets do, in Grotesk 600, on the canvas colour.

**The Forty-Four Rule.** Every target is at least 44 × 44pt. Pills are 36pt tall inside a 44pt target.

## Elevation & Depth

No shadows. Depth is tone: canvas, panel, raised, selection. The two exceptions are the system's own materials (the chrome's glass and sheet chrome) and the two canvas fades (under the chrome, above the composer), which exist so content can scroll beneath the floating pieces. The grille's unlit cells are flat holes.

## Shapes

Continuous corners at four steps: 18 for groups, cards, tiles and the sheet's conversation group; 16 for the instrument strip; 26 for the composer; 24 for the search capsule; 38 for the menu sheet; capsules for pills, keys, the title pill, the segmented control and the prominent button. The owner's bubble is 20/20/6/20 with the tail on the bottom trailing corner; the assistant has no bubble.

## Components

- **Menu button, glass circles, title pill** — the chrome. The pill shows a state mark (or the breathing dot with "live"), the title and a muted detail; on Chat it also carries a chevron and opens the model picker.
- **Telemetry strip** — at rest one line on the panel ground: the last reply's rate, then watts, temperature and GPU. While a reply runs, four cells with hairline rules: TOK/S with the recent trace in signal, WATTS, TEMP, GPU with a 2pt bar. Tapping opens Machine details.
- **Round key** — a flat 44pt signal disc: Send, Stop and Queue. Disabled it is a raised disc with a muted glyph.
- **Pill** — a 36pt raised capsule with a 15/600 label: signal for the row's primary action, legend for quiet ones, error for destructive ones.
- **Prominent** — a 52pt signal capsule for the one committing action on a screen (Connect securely, New conversation, Download).
- **Group and row** — the panel ground, rows 12 × 16 with a 16/600 title, a 13 muted detail, an optional mark, an optional mono reading at the trailing edge, hairlines inset 16.
- **Destination row** — the menu's destination: symbol in muted, name, and its reading at the trailing edge; 52pt minimum, hairlines between, on the sheet panel ground.
- **Segments** — a panel capsule with 3pt padding whose chosen segment sits on the selection ground.
- **Composer** — a glass capsule at 26 with 4pt padding holding the muted tool icons, the field and the key.
- **State mark** — 8pt by form: solid ready for live, solid signal for answering, dashed for changing, open for idle, struck for unavailable. The breathing mark is the 7pt signal dot that pulses (still under Reduce Motion).
- **Memory grille, model track, tuning scale, rate figure, meter** — the instruments, unchanged in construction, recoloured to this ramp.

## Do's and Don'ts

### Do:

- **Do** put every figure, reading and timestamp in Space Mono, and every title, row and sentence in Space Grotesk.
- **Do** keep coral in the logo and red for errors and destructive actions.
- **Do** keep the chrome floating: the menu, the pill, the actions, and on Chat the strip, over a canvas fade.
- **Do** print "—" for a reading the fleet did not make.
- **Do** carry state by the mark's form, with the breathing dot for anything answering right now.

### Don't:

- **Don't** show a tab bar, a large title, or a navigation bar on a destination root.
- **Don't** add a shadow, a glow, or a gradient other than the two canvas fades.
- **Don't** use glass on anything that sits in the content.
- **Don't** colour a figure or a heading.
- **Don't** set a number in Grotesk or a sentence in Mono.
- **Don't** invent a fourth Grotesk weight or a fifth figure size.
