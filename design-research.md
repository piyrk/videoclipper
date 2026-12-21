# Clipper Factory — design research note (21 Dec 2026)

Brief from Piyush: a separate interactive dashboard/showcase for the platform.
"Jo dikhta hai wahi bikta hai" — visitors should *see* how it works and want
it. It must look designed by a senior human product designer, not AI-generated.

## What current product design actually looks like (2026)

- **Show the product, don't describe it.** High-converting product pages put a
  real, interactive product demonstration above or just below the fold —
  Linear, Vercel, Raycast all lead with the tool itself, not adjectives.
  Outcome-first hero copy, real UI, minimal friction.
- **Quiet chrome, loud data.** Linear's 2026 refresh and Vercel/Stripe
  dashboards: the frame around the data drops in contrast so the data stands
  out. 1px hairline borders instead of heavy shadows, one accent colour,
  red/amber/green reserved for status, no different-coloured icon on every
  KPI card — the number is the point.
- **Bento grids are the structural default** for feature sections (Apple →
  Notion/Linear/Vercel), but varied tile sizes must signal importance; a bento
  of identical tiles is layout costume.
- **Typography does structural work.** Real size/weight contrast, negative
  tracking on headings, `clamp()` display sizes (hero ~48–72px, not 120px),
  tabular numerals for stats. One font at one weight reads as generated.
- **Spacing is a system, not vibes.** 4/8px base scale, generous air
  (card padding 24–32px, grid gaps 16–24px), aligned grid, left-aligned text
  as default; centring only for short single items.

## What makes a page look AI-generated (the tells) — and the fixes applied

| Tell | Fix applied in dashboard.html |
|---|---|
| Purple/blue gradient, gradient headline text, violet glow | One flat emerald accent on near-black neutrals; gradients only inside the phone mock where they depict video |
| Glassmorphism + aurora blobs everywhere | Opaque panels + hairlines; blur only on the sticky nav over scrolling content |
| Same radius + soft shadow on everything | Radius system: buttons 8px, cards 14px, phone 30px; shadows only on the phone/floating elements |
| Emoji / generic icons in coloured circles | Inline SVG line icons, monochrome, only where they aid scanning |
| Everything centred, three identical feature cards | Left-aligned hero and sections; asymmetric bento, each tile a working mini-demo with specific numbers |
| Filler copy ("unlock the power", "seamless") | Specific copy: Whisper medium, RTX 3050 4GB, 35–75s, 1080×1920, 5–10 Shorts/day |
| Vague social proof | None invented — labelled mock data, real product states instead |
| Uniform section rhythm | Varied section sizes/layouts: hero split, stepped flow, bento, status board, calendar |
| Over-animation | Motion with a job: step transitions, count-ups, karaoke timing, approval feedback. 150–300ms, ease-out, `prefers-reduced-motion` respected |

## Motion principles applied

- Every animation clarifies, guides, or confirms — otherwise it is cut.
- Entrances ease-out; micro-feedback 100–200ms; nothing over ~500ms except
  deliberate loops (karaoke word timing, pipeline progress) that depict the
  product working.
- Keyboard parity: interactive demos work with buttons/keys, not hover-only.
- Reduced motion is a first-class state: spatial motion collapses, final
  values render immediately.

## Decisions for this page

1. Dark, near-black green-tinted neutrals + single emerald accent — matches
   the Review Studio prototype, one brand family.
2. Bricolage Grotesque (display) + Host Grotesk (UI) + JetBrains Mono
   (timestamps/numbers only) — continuity with the prototype, real hierarchy.
3. The hero visual is a working miniature of the product (phone + karaoke
   captions + reviewer score), not an abstract blob.
4. Every feature tile is a small live demo (approval gate, sub-scores, GPU
   queue, karaoke, keyboard review) — the visitor operates the product.
5. Human approval is the story: AI recommends, you approve, nothing
   publishes without you. Automation stays opt-in in copy and demos.

## Sources

- SaaS landing trends 2026 (product-led credibility, bento default, dark
  techno-futurist camp, Linear/Vercel/Raycast exemplars):
  https://agent.tinyfish.ai/research/01a19f3f-9515-7cfb-95ee-5980b06edba2
- Dashboard patterns from Linear/Stripe/Vercel (quiet chrome, hairlines, one
  accent, token themes): https://thekitbase.app/blog/saas-dashboard-design-trends-2026
- Conversion teardowns (show-don't-tell, interactive demo above the fold):
  https://socialanimal.dev/blog/saas-landing-page-examples-2026-conversion-teardowns/
- AI UI design tells and fixes: https://codexdesign.io/guides/ai-ui-design-tells
- Design restraint / anti-AI-slop: https://skillmd.com/skills/abdullahamjad0067-code/design-restraint
- Why AI-built UI looks the same: https://medium.com/@Kittiphon_Kamnuan/why-every-ai-built-ui-looks-the-same-and-what-developers-can-do-about-it-1ed2782dbfc5
- Microinteraction principles (motion with intent, reduced motion):
  https://raw.githubusercontent.com/nexu-io/open-design/f5802718403f1d473ed7bf4acde4ab12b9e2a361/plugins/community/hallmark/references/microinteractions.md
- Motion polish / restraint: https://www.skillopedia.ai/skills/motion-polish

## Scroll-driven animation + black design (21 Dec 2026, voice-note follow-up)

Brief: as the visitor scrolls, things design/change and new text/details
arrive; black as the interactive design colour, shades inspired by top
developer-designed sites.

### Research findings

- **CSS scroll-driven animations are Baseline Newly available (Oct 2026)** —
  Chrome 115, Safari 26, Firefox 159. `animation-timeline: scroll()` maps
  progress to a scroller (progress bars, parallax); `view()` maps to an
  element crossing the viewport (reveals). They run off the main thread,
  no scroll listeners. `animation-timeline` must come *after* the
  `animation` shorthand (the shorthand resets it), and a tiny non-zero
  duration keeps Firefox happy. Fallback discipline: visible resting state
  first, scroll animation layered inside `@supports`, never `opacity:0`
  outside it — unsupported browsers get final state, not invisible content.
- **GSAP ScrollTrigger patterns** (implemented natively here, no CDN):
  basic trigger (fire on enter ≈ IntersectionObserver), scrub (animation
  progress = scroll progress, forward and back), pin + timeline (section
  holds while sequenced reveals play). Apple-style pages are pinned scenes:
  the visitor controls the projector, beats replace sections, one point
  per scene. Native equivalent: tall section (340vh) + `position:sticky`
  stage + scroll-progress → step index, with click scrolling to the
  matching position so scroll remains the single source of truth.
- **Black done right**: leading dark themes rarely use pure #000 as the
  only surface — Linear/Vercel/Raycast layer near-blacks (#08090a canvas,
  #141516 surface, #1d1e20 raised, white/8% hairlines, off-white text
  #f7f8f8, muted grey that still passes AA). Pure black is reserved for
  the page floor/deepest layer; elevation comes from layered greys, not
  shadows. One accent, budgeted like a scarce resource. Here: #000 floor,
  #0a0a0a/#0e100f/#161918 layers, emerald only.
- **Motion discipline**: parallax speed differentials small (hero copy
  −26px, stage +34px over one viewport), reveals 600ms ease-out with
  stagger, ticker velocity responds to scroll delta then decays.
  `prefers-reduced-motion` disables pin/parallax/ticker/reveals and shows
  final state; pin only on wide+tall viewports so mobile never traps.

### Applied in dashboard.html

Scroll progress line (CSS `scroll()` timeline, JS fallback), hero
parallax/fade, sticky pinned How-it-works driven by scroll (click scrolls
to step, autoplay yields while pinned section is in view), staggered
blur-rise reveals, heading word-reveal + kicker line-draw, stats/bars on
enter, bento/board/calendar stagger, scroll-reactive ticker, black layered
system. Browser-check tells fixed: richer CSS podcast scene instead of
grey silhouette, dead-space fills, wrap fixes, calendar today computed by
JS (Monday-first), approve button checkmark/disabled state, factory tile
labelled 6 of 10 clips with separate week dots, micro-label contrast up.

### Sources

- CSS scroll-driven animations, Baseline Oct 2026, support + fallback:
  https://flaviocopes.com/css-scroll-driven-animations/
  https://www.tamingui.com/guides/scroll-driven-animations-replace-listeners/
  https://www.equero.dev/posts/css-scroll-driven-animations-guide/
  https://syedtasavour.com/journal/css-scroll-driven-animations-scroll-view-timelines
  https://dev.to/richicodes/scroll-driven-animations-are-baseline-at-last-3c8g
- ScrollTrigger pin/scrub/trigger patterns, Apple-style scroll stories:
  https://kinepage.app/guides/gsap-scroll-stories-without-webgl
  https://code-and-design.org/tutorials/gsap-scrolltrigger-tutorial/
  https://lobehub.com/skills/scanady-nexus-agents-design-scroll-storytelling
  https://vulk.dev/blog/how-to-build-an-apple-style-scroll-website-with-ai
- Black/near-black layered design systems:
  https://www.colormixed.com/fashion/black-in-web-design-dark-mode-done-right-in-2026
  https://claude-design-skills.convoke.software/styles/linear-dark-saas
  https://www.bonniexu.com/blogs/blog-ui-style-cheatsheet
  https://kevinchamplin.com/blog/distinctive-web-ui-design-field-guide
