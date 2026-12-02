# Ordo AI Decision OS — Release Record

## Current public Site release: v27 · Research tab · 2026-09-29

- **Live site:** https://ordo-ai-decision-os-jihyu.jihyunkims495.chatgpt.site/#research
- **Research experience:** monitoring-agent profile and brand scope; reviewed source observations; separate market-search and first-party customer panels; sample seasonal, acceleration and risk readouts; season comparison; source criteria; MD review boundary.
- **Graph interactions:** 7-day, 4-week and 12-month sample ranges; point-level values on hover, focus and touch; metric cards open related report sections.
- **Search control:** opens a feature explanation only. It does not perform a search or call an AI service.
- **Data boundary:** no Naver DataLab or GA4 live connection, no active 08:00 KST schedule. Sample metrics are synthetic and not observed market or customer data. MD approval remains required for operational decisions.
- **Updated public project sources:** `app/` mirrors the current static-site UI source, and [Research documentation](./RESEARCH.md) records sources, limitations and implementation status.

## Historical baseline: v6 — 2026-09-18

The remaining record describes the earlier static release. Its version numbers and limitations are historical.

Recorded on 2026-09-18 (Asia/Seoul) from the prototype's `main` branch.

## Included experience

- Entry page with the restored Ordo headline treatment and motion.
- Today review workflow, including order collection, review state, archive behavior, and calendar-derived next-week briefing.
- Overview with weekday sales behavior, prior/current-week comparison, adjustable sales-share simulation, KPI deltas, analyst briefing, reassessment list, and FX history.
- Decisions with complete REORDER / WATCH / HOLD views, item-level evidence, risk presentation, and decision controls.
- Simulator with item-specific scenarios, quantity adjustment, assortment rationale, and downstream KPI recalculation.
- Reports with item reports, consolidated analysis, daily observations, forecasts, decisions, and risk sections.
- Brand calendar and quick guide overlays without forced decision-page navigation.
- Shared graph reveal motion from left to right, plot-visibility triggering, hover/focus/touch interaction, and reduced-motion support.

## Final interaction and design checks

- Graph interactions are shared across the main analytical tabs and start when each plot enters the viewport.
- Forecast and no-order series remain visually and numerically distinguishable.
- Overview reassessment heading spacing reflects the final annotated layout.
- Pretendard and Pixelify Sans assets are bundled with the public static build.
- Entry is the initial page when the site opens without a hash route.

## Verification recorded for this release

- Chart interaction checks: 9/9 passed.
- FX widget checks: 8/8 passed.
- Interface behavior checks: passed.
- Public asset revisions verified after deployment: charts v9, workbench v5, motion v5, FX widget JS v3 / CSS v2.

## Data boundary

This is a public static prototype. Its order feed, forecasts, currency history, recommendations, and decision outcomes are deterministic demonstration fixtures; this record does not claim a live database, production scheduler, external AI inference service, or real purchase-order transmission.
