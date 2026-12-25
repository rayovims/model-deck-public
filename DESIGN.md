# Design

Model Deck is a desktop workspace for AI running on the owner's hardware. The
web client uses the full available display; the native iOS app supplies the
phone experience. Both share the open O identity and neutral, high-contrast
palette. Desktop panes keep navigation, work and live readings visible together.

## Colour

Dark only, with a slate-tinted neutral ramp and one off-white accent. The logo’s
coral belongs to the mark alone. The source of
truth is `app/styles/tokens.css`; iOS uses the matching `DeckTheme` values.

| Token          | Hex     | Job                                     |
| -------------- | ------- | --------------------------------------- |
| `--canvas`     | #0E1114 | workspace ground                        |
| `--panel`      | #14171B | grouped controls and detail panes       |
| `--raised`     | #20252B | selections and hover                    |
| `--hole`       | #0A0C0E | inputs and code                         |
| `--hairline`   | #2E353C | dividers                                |
| `--tick`       | #6B747D | instrument scales                       |
| `--text`       | #F2F4F5 | primary text                            |
| `--text-2`     | #CFD4D9 | secondary emphasis                      |
| `--text-muted` | #A1A9B1 | labels                                  |
| `--text-faint` | #858E97 | tertiary text on canvas                 |
| `--signal`     | #F2F4F5 | actions, focus, selection, live needles |
| `--on-signal`  | #14171B | text on the signal                      |

There are no gradients, glows or decorative shadows. State keeps a shape and
text label as well as colour. Surface differences and quiet borders establish
depth. Panels use a 14px radius, groups 12px, controls 8px; compact action pills
and the round send key retain their functional shapes.

## Type

Mona Sans, self-hosted from `public/fonts` (variable weight 200–900, width 75–125%, SIL OFL). Its width axis is load-bearing: every speed figure and scale numeral is pinned to `wdth 125`, the web equivalent of the iOS app's expanded numerals.

Digits are **proportional everywhere**, set once as `font-feature-settings: 'tnum' 0, 'pnum' 1` on `body`. Mona Sans slashes the zero in its tabular figures, and the owner chose plain zeros over fixed-width digits on 2026-09-15. That one declaration outranks any `tabular-nums`, so do not add them; align number columns by right-aligning them.

Sizes: caption 12, footnote 13, subheadline 14, body 15, headline 17/600, section title 15/600, page title 28/700 (32 on phones) at -0.02em. Speed figures: 64px hero on Developer, 40px in the Chat panel, 15px in rows. Reading text is 16px with a 54ch cap, which measures 72–74 characters in this face.

## Instruments

`components/instruments.tsx`, with the pure logic in `lib/instruments.ts` and tests in `tests/instruments.test.ts`.

- **TuningScale** — a printed scale with one needle. The dial takes a whole number of ticks at a fixed 13px pitch and never stretches, so the instrument reads the same on a phone and at a desk. Its width is definite (`intervals × pitch + 1`), which lets it sit in a content-sized column beside its own reading; a percentage there collapses it. The ceiling is sticky (`ScaleCeiling`) so the dial does not rescale on every sample. Live needle in signal, resting needle muted with an open ball, none at all with no reading.
- **RateFigure** — one construction at every size, one decimal, a light em dash with no reading, "≥" before a lower bound, "estimated" beside an estimate.
- **StateMark** — 8px: solid for live, dashed ring while changing, open ring at rest, struck ring when unavailable.
- **InstrumentRow** — muted label left, reading right. This is how memory is shown: `Memory, Spark 1` / `105 of 122 GiB in use`. Memory is never a bar, a dot grille or a meter; the owner removed the grilles on 2026-09-15 because they spend too much space on one reading.
- **ModelTrack** — a model's life as one hairline with four stops: On disk, Loading, Ready, Answering.
- **InstrumentPanel** — the panel ground with its top highlight, sections split by hairline rules.

Meters survive only where progress is real: download bytes, model loading, prompt processing.

## Controls

Restyled through the shadcn primitives' own variants, so a primitive default never has to be fought with `!important`. Pills are capsules: signal label for the primary row action (Chat, Load, Wake up, Download), text label for quiet ones, error label for destructive. The round 44px signal key is Send, Stop and Queue. Inputs sit on `--hole` with a 12px radius, 16px text on phones. Radii: panels 14, grouped lists 12, controls 8, pills and keys full. Spacing steps of 4; gutters 28px at the desk, 16px on phones.

Browser surfaces are themed from the palette — scrollbar, caret, `::selection`, focus ring, underline offset — because the parts you did not draw still carry the design.

## Layout

Desktop is a 232px rail on the canvas: brand mark, nine destinations (Chat, Tasks, Library, Machines, Create, Voice, Discover, Developer, Usage), then the fleet as written instrument rows with lane activity, then Downloads, Settings and the connection line at the foot. There is no top bar. The view opens with its large title and grouped panels.

Desktop workspaces have no outer maximum width. Prose retains its readable measure; lists and detail panes fill the available space.

Every desk view holds its height and its panes scroll inside; the page itself scrolls only on phones and in windows too narrow for the panes to sit side by side. Rebuilt from the Claude Design mocks on 2026-09-17:

- **Chat** is three columns. The conversations (240px, from 1280px) carry a filter and day groups. The thread has a head with the model, its machine and the conversation on one line and the conversation's actions (copy, delete) at the right, messages at 760px and the composer at 840px, both centred. The instrument column (300px, from 1024px) holds the rate figure and dial with the reply's readings beneath (output, prompt, first token, context used, elapsed), the machine's memory and readings as a grouped list, and the conversation's settings with Edit. Narrower windows keep the instrument panel above the thread and the settings control in the head.
- **Library** groups profiles by the machine that runs them, with each group's free memory in its head. A row is the model, its runtime, context and parallel requests, a stage track and its Chat and Load or Unload pills. From 1200px the chosen profile opens in a 380px pane beside the list: its facts, sampling defaults with Edit, this session's figures, and Remove profile in the foot. Narrower windows keep the settings and remove controls in the row.
- **Machines** is one row of tiles, one per machine (mark, name and kind, the free memory as the figure, activity and readings), and the chosen machine's panel beneath: identity, free memory, facts and its power control on the left; its models with Open chat, downloads heading to it and its requests on the right. Add a machine is a dialog. Below 1200px the tiles pair up and the panel stacks.
- **Discover** keeps the result list beside a 420px repository pane from 1200px: revision, license, access and where copies already are, the files, the destination and the Download key. Narrower windows open the pane as a sheet.
- **Studio** keeps the project list, or one project's singers, shot list (a cue sheet with m:ss.s timecodes and shots picked for the run), keyframe contact sheet and previews, beside a 360px rail from 1100px: the run panel, the job with its log on `--hole`, and the machines the studio uses, each with its GPU load as the one figure and dense rows beneath. Step progress is a row of `StateMark`s. Phones stack the rail under the project and turn both tables into labelled rows.
- **Voice** keeps the saved voices and scripts in a 280px column beside the open script. A script is one row per line: its words, its direction and its takes as rows beneath it, each with the browser's own audio player, the newest first. Word tags show only on the line being edited, and an error sits beside the control that raised it, never at the top of the page. Phones stack the column above the script.
- **Usage** is the odometer. Today's tokens are the one hero figure, beside a panel with what the same tokens would cost on OpenRouter and the machines' GPU energy. Below, the totals since the owner's start date sit beside a table of days, then a models table with each model's cloud price and the apps as rows. Prices and energy that are not known show a dash or a range, never an estimate passed off as a reading. Below 1000px of page width the panels stack.
- **Developer** is the bench: a 352px instrument column (the rate figure and dial, the in-flight rows, the request log) sits beside the followed request, a panel that fills the height with the reply scrolling inside it, and the session's requests beneath as a collapsible strip. Below 900px of page width the pieces stack.

Phones have no drawer: a 44px status strip, the view, and a five-tab capsule at the thumb. Voice shares the Create tab there: a two-button switch above the view moves between Images and video and Voice, so every tab keeps its 44px target. The strip and the capsule hide when the keyboard is up (`data-compact-viewport`) so the composer stays in the visible viewport. The phone query is one string everywhere, in CSS and in `hooks/use-mobile.ts`: `(max-width: 800px), (hover: none) and (pointer: coarse) and (max-height: 600px)`.

Stylesheets are split per surface under `app/styles/`, imported in destination order by `app/globals.css`, with app rules in `@layer components`.

## Motion

Transform and opacity, ease-out `cubic-bezier(0.22, 1, 0.36, 1)`. The one authored moment is the needle settling over 350ms. Model track 250ms, dialogs 200ms in and 150ms out. Nothing animates on navigation, tab switches or Send. Under `prefers-reduced-motion` transforms become fades and the functional loaders keep running.

## Deliberate divergences

- **Phone chat uses compact readings.** Output and prompt speeds use row-sized `RateFigure` readings above dense memory, GPU, power and temperature rows. The dial and explanatory paragraphs stay on desktop. Active prompt processing has a short status line and a thin, unanimated bar only when progress is measured, leaving room to read the conversation.
- **Proportional digits**, above, against the usual rule of tabular figures in columns.
- **The direction contract does not survive the build.** It opens `app/styles/tokens.css` as a `/*! */` comment and is correct in source, but Vite hardcodes `legalComments: 'none'` for CSS minification, so the production bundle carries no comments. Fixing it would mean swapping the app's CSS minifier for the sake of a comment.

## Not canonised

The app ships two mentions of Mona Sans that the mechanical detector flags as an overused font. They are not: Mona Sans is not on its list, it is self-hosted, and its width axis is doing real work. The finding is recorded here as answered, not as a rule.
