# geepsick — project instructions

Extracted on 2026-12-22 from the Perplexity project **geepsick** (uuid `3f385c24-d395-40c6-9bad-bfabb507aca4`,
slug `geepsick-PzhcJNOVQMabrb.rtQespA`). Raw responses are in `project/`.

## What the project itself contains

- **Name:** geepsick (folder emoji 📁)
- **Project instructions field:** empty — nothing had been saved in the project's Instructions panel
- **Description:** empty
- **Sources / project files:** none (`project_files/tree` returns 0 files, 0 entries)
- **Memory:** `memory_mode: open`, knowledge base off, brain auto-update on — no project memory items were found
- **Composer defaults:** Computer on by default
- **Teammate defaults:** model `pplx_asi`, reasoning effort `medium`
- **Owner:** `iueeeu` (organization project)
- **Models that answered this project's sessions on the website:** the user asked for the AXROSEN portfolio
  three times with three different models, plus two Computer (`asi`) tries that were blocked for insufficient credits:
  - `geminineon` — Gemini 4 Neon → `project/sessions/artifacts/axrosen_3d_portfolio.html` (≈43 KB, build script `1241fc8c_build.py`)
  - `claude55sonnet` — Claude Sonnet 5.5 → `project/sessions/artifacts/index.html` (≈23 KB, build script `345a6fa8_build.py`)
  - `gpt6_2_sol` — GPT-6.2 Sol → `project/sessions/artifacts/AXROSEN.html` (≈8.9 KB, build script `e9bb9132_build.py`)
  - `pplx_asi_fable_5` — Claude Fable 5.2 (Computer) — blocked, no output
  → same Sonnet model on the API: `anthropic/claude-sonnet-5-5`
- **Agent model chooser default:** `claude55sonnet`

## Standing brief — AXROSEN

This is the prompt every session under "geepsick" starts from. Treat it as the standing creative direction
whenever the user asks for AXROSEN work, and as the house style for this project generally.

> Create an insanely sophisticated, ultra-realistic, heavy 3D portfolio website for **AXROSEN** — treat it
> as a world-class digital brand, not a typical portfolio template. Push the limits of visual design,
> cinematic motion, advanced WebGL/Three.js effects, photorealistic materials, immersive transitions, and
> experimental interactions. Take complete creative control over the art direction, layout, typography,
> storytelling, and technical implementation. Make it feel like a $100K award-winning digital experience
> that nobody has seen before — obsess over every pixel, interaction, and detail.

## Where the last session landed

The most recent session delivered `index.html` as a single file. Its own notes, so future work stays consistent:

- **Stack:** Three.js 0.160 and fonts from CDNs (needs internet). Served with `python -m http.server 8000`.
- **Look:** near-black, warm and cold light accents, a single ember-orange highlight.
  Type: Syne 800 (headlines), Space Grotesk (body), JetBrains Mono (labels).
- **Hero:** liquid-metal icosahedron (128 subdivisions) with a custom vertex shader (3-octave simplex noise)
  and a fragment shader faking a studio environment (softboxes, strip lights, rim light, thin-film
  iridescence, Fresnel glow, sharp specular). Cursor pushes into the surface; click-hold ripples harder.
- **Scene:** 22,000 additive-blended particles reacting to scroll, three orbiting halo rings, post-processing
  (bloom, chromatic aberration, film grain, vignette) that intensifies with scroll speed.
- **Motion:** counter loader → curtain lift; four-act scroll story (Genesis / Studio / Work / Contact)
  moving and recolouring the hero; eased smooth scroll; project list with hover-driven floating shader card;
  magnetic contact button, inverting cursor, blur-in text, outline marquee, scroll progress bar, live Dhaka clock.
- **Knobs:** `.proj` rows carry `data-c` (colour) and `data-h` (hue); particle count `N` and
  `IcosahedronGeometry(1.7, 128)` are the performance levers; mobile uses lighter values.
- **Untested at the time:** never opened in a browser, frame rate never measured.

## Sessions in the project

| When (UTC) | Mode | Status | Title |
| --- | --- | --- | --- |
| 2026-12-22 13:56 | copilot | completed | AXROSEN 3D portfolio brief (same brief, 3rd try) |
| 2026-12-22 13:56 | copilot | completed | AXROSEN 3D portfolio brief (2nd try) |
| 2026-12-22 13:55 | copilot | completed | AXROSEN 3D portfolio brief (1st try) |
| 2026-12-22 13:54 | asi | blocked | Design the AXROSEN Digital Experience |
| 2026-12-22 13:52 | asi | blocked | Greeting |

"blocked" = the session hit "Insufficient credits" on the website.
