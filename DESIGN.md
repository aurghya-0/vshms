---
name: VSHMS
description: Clinical standard, played straight. A calm, light, keyboard-first workspace for small-hospital front desks, with one blue accent and state colours reserved for meaning.
colors:
  accent: "oklch(50% 0.15 252)"
  accent-hover: "oklch(43% 0.15 252)"
  accent-ink: "oklch(40% 0.14 252)"
  accent-line: "oklch(84% 0.06 252)"
  accent-soft: "oklch(96% 0.022 252)"
  on-accent: "#ffffff"
  ground: "oklch(97.8% 0.004 255)"
  rail: "oklch(95.6% 0.007 255)"
  surface: "oklch(100% 0 0)"
  surface-2: "oklch(98.4% 0.004 255)"
  line: "oklch(91% 0.006 255)"
  line-strong: "oklch(80% 0.01 255)"
  ink: "oklch(21% 0.014 258)"
  ink-2: "oklch(40% 0.014 258)"
  ink-3: "oklch(47% 0.013 258)"
  ok: "oklch(42% 0.11 155)"
  ok-soft: "oklch(95.5% 0.035 155)"
  warn: "oklch(44% 0.1 62)"
  warn-soft: "oklch(95.5% 0.05 85)"
  danger: "oklch(45% 0.17 25)"
  danger-soft: "oklch(96% 0.03 25)"
typography:
  title:
    fontFamily: "Noto Sans, Noto Sans Devanagari, Noto Sans Bengali, system-ui, Segoe UI, sans-serif"
    fontSize: "1.375rem"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.01em"
  headline:
    fontFamily: "Noto Sans, Noto Sans Devanagari, Noto Sans Bengali, system-ui, Segoe UI, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 600
    lineHeight: 1.3
  body:
    fontFamily: "Noto Sans, Noto Sans Devanagari, Noto Sans Bengali, system-ui, Segoe UI, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "tnum"
  label:
    fontFamily: "Noto Sans, Noto Sans Devanagari, Noto Sans Bengali, system-ui, Segoe UI, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 600
    lineHeight: 1.5
  caption:
    fontFamily: "Noto Sans, Noto Sans Devanagari, Noto Sans Bengali, system-ui, Segoe UI, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0.02em"
rounded:
  sm: "4px"
  md: "6px"
  lg: "8px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
  xxl: "32px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 16px"
    height: "44px"
  button-primary-hover:
    backgroundColor: "{colors.accent-hover}"
    textColor: "{colors.on-accent}"
  button-default:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "0 16px"
    height: "44px"
  button-default-hover:
    backgroundColor: "{colors.surface-2}"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.ink-2}"
    rounded: "{rounded.md}"
    height: "44px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "44px"
  seg-option-selected:
    backgroundColor: "{colors.accent-soft}"
    textColor: "{colors.accent-ink}"
    rounded: "{rounded.md}"
    padding: "0 14px"
    height: "44px"
  badge-ok:
    backgroundColor: "{colors.ok-soft}"
    textColor: "{colors.ok}"
    rounded: "{rounded.pill}"
    padding: "0 8px"
    height: "24px"
  badge-warn:
    backgroundColor: "{colors.warn-soft}"
    textColor: "{colors.warn}"
    rounded: "{rounded.pill}"
    padding: "0 8px"
    height: "24px"
  badge-danger:
    backgroundColor: "{colors.danger-soft}"
    textColor: "{colors.danger}"
    rounded: "{rounded.pill}"
    padding: "0 8px"
    height: "24px"
  notice:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "12px 14px"
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.lg}"
  rail:
    backgroundColor: "{colors.rail}"
    textColor: "{colors.ink-2}"
    padding: "16px 12px"
    width: "244px"
  nav-item-current:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    height: "44px"
  table-head:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink-2}"
    typography: "{typography.caption}"
    padding: "9px 16px"
  kbd:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-3}"
    rounded: "{rounded.sm}"
    typography: "{typography.caption}"
---

# Design System: VSHMS

## Overview

**Creative North Star: "The Front Desk Standard"**

The clinical standard, played straight, at a Linear level of craft: a calm, conventional healthcare workspace with no signature quirk and no themed world. Its only job is to get a receptionist from the queue to a saved bill in the fewest keystrokes, on a shared low-end laptop under bright light. The user chose this direction at the decision round, and it is a binding commitment in PRODUCT.md.

It is an Operate surface in a light theme, chosen from the use scene (bright front desk, 1366x768, sometimes a 10-inch tablet). Neutrals are tinted a hair toward blue. A cool app ground carries white work surfaces, and the rail and toolbar sit a step cooler than the ground. Structure comes from 1px hairlines and tonal layers; shadow appears only on layers that float. One blue accent marks primary action, selection and focus and nothing else. Green, amber and red mean state and always travel with an icon or a word.

The system is keyboard-first (F2, F3, F4, F5, Ctrl+S, Esc, ?) and shows its shortcuts as `kbd` hints inside the controls they trigger. All data in the shipped screens is synthetic demo data.

**Key Characteristics:**
- Light, high-contrast, cool-tinted neutrals; white work surfaces on a cool ground.
- One accent (blue); state colours are reserved and never carry meaning alone.
- One family, Noto Sans, with Noto Sans Devanagari for Hindi and Marathi and Noto Sans Bengali for Bengali, on a fixed six-step scale.
- 44px minimum for every interactive target.
- Hairline borders and tonal layers instead of shadows; 4, 6 and 8px radii.
- Tabular numerals everywhere (body default), so money and IDs align.
- Vendored fonts and scripts only; nothing loads from a CDN.

## Colors

Cool, quiet neutrals with a single saturated blue. Chroma stays under 0.02 in the neutrals; the hue is 255-258 throughout.

### Primary
- **Clinical Blue** (oklch(50% 0.15 252)): primary buttons, the brand mark, selected state fills, the focus ring, the caret and accent-coloured checkboxes. Hover deepens to **Clinical Blue Deep** (oklch(43% 0.15 252)).
- **Blue Ink** (oklch(40% 0.14 252)): links, selected text inside soft blue fills, avatar initials and the "with doctor" badge.
- **Blue Mist** (oklch(96% 0.022 252)) and **Blue Edge** (oklch(84% 0.06 252)): the soft fill and border for selected segmented options, the selected login person, suggestion hover, the family banner, the accent badge, text selection.

### Neutral
- **Cool Ground** (oklch(97.8% 0.004 255)): page background.
- **Rail Grey** (oklch(95.6% 0.007 255)): rail, tab track, login backdrop; the topbar is Cool Ground at 92% with an 8px blur.
- **Paper** (oklch(100% 0 0)) and **Paper Tint** (oklch(98.4% 0.004 255)): work surfaces, and table heads, hover rows and read-only or disabled fields.
- **Hairline** (oklch(91% 0.006 255)): panel, table and section dividers.
- **Hairline Strong** (oklch(80% 0.01 255)): borders of every interactive control.
- **Ink** (oklch(21% 0.014 258)), **Ink Secondary** (oklch(40% 0.014 258)), **Ink Tertiary** (oklch(47% 0.013 258)): primary text, supporting text, hints and placeholders. Ink Tertiary is the lightest text colour allowed.

### State
- **Paid Green** (oklch(42% 0.11 155) on oklch(95.5% 0.035 155)): done, paid, success.
- **Caution Amber** (oklch(44% 0.1 62) on oklch(95.5% 0.05 85)): to billing, expiring, low.
- **Alert Red** (oklch(45% 0.17 25) on oklch(96% 0.03 25)): errors, allergy, overdue, required marks.

### Named Rules
**The One Voice Rule.** Blue is for primary action, selection and focus only. It is never decorative, never a heading colour, never a chart series.

**The Never Alone Rule.** Green, amber and red always sit beside an icon or a word (badges carry an icon, errors carry the alert icon, notices carry an icon). Meaning must survive black-and-white printing and colour-blind readers.

**The Cool Layer Rule.** Depth is tonal: Ground, then Paper for work, with Rail Grey for navigation chrome. Do not add a third background colour for decoration.

## Typography

**Display Font:** none; the interface has no display face.
**Body Font:** Noto Sans (variable, weight 100-900), with Noto Sans Devanagari, Noto Sans Bengali, system-ui, Segoe UI, sans-serif behind it.
**Label/Mono Font:** same family; tabular numerals stand in for mono.

**Character:** One humanist family that covers English and Hindi with matching colour and x-height, so a bilingual line reads as one voice. Hierarchy comes from size and weight, never from a second face.

### Hierarchy
- **Title** (600, 22px / 1.375rem, 1.25, -0.01em, balanced): the single h1 of each page.
- **Headline** (600, 18px / 1.125rem): form section headings, patient name in the strip, net total.
- **Body** (400, 15px / 0.9375rem, 1.5): all content, buttons, inputs; h2 panel headings are 600 at this size.
- **Label** (600, 13px / 0.8125rem): field labels, secondary text, hints, side headings, help list.
- **Caption** (600, 12px / 0.75rem, +0.02em): table headers, badges, kbd hints, avatars. 12px is the floor.
- The scale also defines 26px (1.625rem) as a token; the shipped screens do not use it yet.

Scale ratio is about 1.2, fixed in rem (12 / 13 / 15 / 18 / 22 / 26). There is no fluid type.

### Named Rules
**The Tabular Rule.** Body sets `font-variant-numeric: tabular-nums`, and money, token numbers, UHIDs and quantities right-align (`.num`, `.input--num`). Amounts use lakh/crore grouping and dates DD-MM-YYYY.

**The One Family Rule.** No second typeface, no system display face. Hindi uses the `.hi` class so Devanagari leads the stack.

## Layout

A two-column shell: a sticky 244px rail (72px icon-only at 1024px and below) and a fluid main column. The topbar is sticky at 64px minimum, holding one global search (max 520px) and the primary New patient button. Page content is capped at 1240px with 24px 32px 48px padding (20px sides at tablet).

Content grids: Home is a fluid column plus a 280px side column (stacks at 1100px); registration is fluid plus a 340px sticky side panel at top 80px; billing mirrors it with a sticky summary (both stack at 900px). Forms use a 12-column grid with 16px gaps (c3 to c12 spans), and every column collapses to full width at 720px. At 720px the rail becomes a top row and the queue table restacks into three-line rows (token, patient and status, doctor and wait, actions) with the header row visually hidden.

Spacing rhythm: 4, 6, 8, 10, 12, 16, 20, 24, 32, 48px. Form sections are separated by 24px padding and a hairline, not by cards. Table rows are 56px high; list rows have 9px vertical padding.

Print hides the rail, topbar and help and sets a white body.

## Elevation & Depth

Flat by default. Depth is tonal (Ground, Paper, Rail Grey) plus 1px hairlines. Shadows exist in two places only: a 1px touch under the selected nav item, selected tab and login panel, and a floating shadow on the suggest list and the keyboard-help popover.

### Shadow Vocabulary
- **Touch** (`box-shadow: 0 1px 2px oklch(20% 0.02 255 / 0.1)`): selected nav item, selected tab, login panel.
- **Float** (`box-shadow: 0 1px 2px oklch(20% 0.02 255 / 0.08), 0 8px 24px oklch(20% 0.02 255 / 0.12)`): suggest list and help popover only.

### Named Rules
**The Floating Only Rule.** A resting panel, card, summary or table never takes a shadow. Float is reserved for layers that overlay content.

## Shapes

Quietly rounded, never pill-shaped except badges. Controls, nav items, notices and the brand mark use 6px (`md`); panels, summary, side panels, popovers and the patient strip use 8px (`lg`); kbd keys, tabs inside the track and skip link details use 4px (`sm`); badges and the avatar are fully round (999px, 50%). Borders are always 1px; inputs and controls use Hairline Strong, containers use Hairline. A kbd key has a 2px bottom border to read as a key. The only dashed border is the placeholder box.

## Components

### Buttons
- **Shape:** 6px radius, 44px minimum height, 16px side padding, 15px / weight 500, 8px gap between icon and label.
- **Primary:** Clinical Blue fill, white text, same-colour border; hover deepens to Clinical Blue Deep. One per view (New patient, Save).
- **Default:** Paper fill, Hairline Strong border; hover moves to Paper Tint and Ink Tertiary border.
- **Ghost:** transparent, Ink Secondary text; hover fills with oklch(94% 0.008 255). Used in the rail.
- **Small:** 13px text, 14px padding, still 44px high. **Icon:** 44px square.
- **Active:** translateY(1px). **Disabled:** Paper Tint, Hairline border, Ink Tertiary text, not-allowed cursor.
- **Focus:** 2px blue outline at 2px offset on everything (`:focus-visible`).
- A `kbd` hint can sit inside a button, drawn in the button's own colour.

### Inputs / Fields
- **Style:** 44px high, 12px side padding, 6px radius, Paper fill, Hairline Strong border, label above in 13px/600 with a 6px gap.
- **Hover:** border moves to Ink Tertiary. **Focus:** border and 2px outline both Clinical Blue, outline offset 0.
- **Error:** `aria-invalid` gives an Alert Red border and Danger Soft fill, with an alert-icon message (13px, 500) beneath, linked by `aria-describedby`. **Read-only:** Paper Tint fill, Ink Secondary text.
- Numeric inputs right-align (`.input--num`); quantity is 76px wide; PIN boxes are 56px square, 22px, weight 600, centred.
- **Segmented radios:** wrap of 44px option labels with 6px gap; the checked option takes Blue Mist fill, Clinical Blue border and Blue Ink text. The native input is invisible but covers the label.
- Checkbox: 22px, accent-coloured, 44px row.

### Badges and Notices
- **Badge:** 24px high pill, 12px/600, 14px icon, always icon plus word. Variants: neutral (Waiting), accent (With doctor), warn (To billing), ok (Done), danger.
- **Notice:** 6px radius, 12px 14px padding, 13px text, tinted soft fill and matching border, a state-coloured icon, bold lead word, actions pushed right. Variants: ok, warn, danger, plain.

### Navigation
- **Rail:** Rail Grey, 1px right hairline, brand mark (32px blue square, 6px radius, white "V"), then nav, then a spacer, the shortcuts button, device status and the signed-in user at the foot.
- **Nav item:** 44px, 6px radius, icon plus 15px/500 label, `kbd` hint right-aligned. Hover is oklch(92.5% 0.01 255). Current page is Paper with a Hairline border and Touch shadow, with no accent bar.
- **Topbar search:** icon at left, `F3` kbd at right inside the 44px input.
- **Collapsed rail (1024px):** labels, hints and status text become visually hidden, icons centre, a short status code remains; titles carry the names.

### Panels and Tables
- **Panel:** Paper, Hairline border, 8px radius, clipped; head is 56px minimum with a bottom hairline, the h2 pushed left and controls right.
- **Table:** header cells Paper Tint, 12px/600 Ink Secondary; body rows 56px with hairline separators and a Paper Tint hover; row actions right-aligned. The queue shows token in 700 weight, patient name over a 13px detail line, status badge, wait, and one row action.
- **Tabs:** a Rail Grey track with 3px padding; 44px tabs, selected tab Paper with Touch shadow.
- **Empty state:** left-aligned, 32px 24px padding, copy capped at 52ch.
- While an HTMX request runs the results region fades to 60% in 150ms.

### Combo / Suggest list
Input with a floating list below (4px gap): Paper, Hairline Strong border, 8px radius, Float shadow, max 320px tall. Options are 44px rows with name left and 13px detail right; hover and focus fill with Blue Mist.

### Summary and Patient Strip (signature)
- **Patient strip:** Paper, hairline, 8px radius; patient name at 18px/600 with 13px secondary details, wrapping.
- **Summary:** sticky Paper panel with a definition list of 32px rows; the net total is a hairline-topped row at 18px/700; the discount input is 130px wide and right-aligned.
- **Family banner:** Blue Mist strip at a panel's top for linked patients.

### Login
Centred 460px column on Rail Grey. The people list is a stack of 56px selectable rows (avatar plus name and role); the selected row takes Blue Mist and a Clinical Blue border. PIN entry is four 56px boxes.

### Keyboard help
Fixed bottom-right popover, 360px max, Paper, Hairline Strong, 8px radius, Float shadow; a two-column definition list of `kbd` and description. Fades in 150ms.

### Motion
Only one curve and one duration: 150ms with `cubic-bezier(0.16, 1, 0.3, 1)` (exponential ease-out), applied to background, border-colour, colour, box-shadow, opacity and the 1px button press. Nothing bounces, loops or moves layout. Under `prefers-reduced-motion: reduce` every transition and animation collapses to 0.01ms.

## Do's and Don'ts

### Do:
- **Do** keep every interactive target at least 44px high (buttons, inputs, nav, tabs, segmented options, suggest rows, checkbox rows).
- **Do** use Clinical Blue only for primary action, selection and focus.
- **Do** pair every state colour with an icon from the sprite or a word.
- **Do** use the six-step type scale (12, 13, 15, 18, 22, 26px) and never go below 12px.
- **Do** right-align money, quantities, token numbers and IDs with tabular numerals.
- **Do** separate form sections with a hairline and 24px of space instead of boxes.
- **Do** show shortcuts as `kbd` hints inside the control they trigger (F2, F3, F5, Esc).
- **Do** use one 150ms exponential ease-out for every transition, and honour `prefers-reduced-motion`.
- **Do** vendor every font, script and style under `static/`; every screen must work offline.
- **Do** keep Hindi on the same scale and weights, in Noto Sans Devanagari.

### Don't:
- **Don't** add eyebrows or kickers above headings.
- **Don't** use one-sided accent bars (a coloured left or right border stripe) on rows, notices or cards.
- **Don't** nest a card inside a card; a panel contains rows, sections and tables, not more panels.
- **Don't** use glyph or emoji icons; use the drawn SVG sprite (`partials/_sprite.html`, `_icon.html`) only.
- **Don't** link to a CDN, web-font service or remote script.
- **Don't** convey meaning by colour alone, and don't use green, amber or red decoratively.
- **Don't** put shadows on resting surfaces; shadow is for floating layers.
- **Don't** introduce a second typeface, a display face or a type size outside the scale.
- **Don't** use bouncy, elastic or looping motion, or any duration other than 150ms.
- **Don't** add a gradient, a hero image or a themed illustration world; the clinical standard has no signature quirk.
- **Don't** shrink a target below 44px to fit more on screen; shrink content or scroll instead.

<!-- Not canonized, carried by the build: the topbar's translucent backdrop blur (8px) is a one-off, not a system pattern; `.btn--sm` is currently the same 44px height as the default button, differing only in padding and 13px type; the 26px `--text-2xl` token and the `.c3` grid span are defined but unused by the shipped screens. -->
