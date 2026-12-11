# ci-doctor brand assets

The mark is a **log cross**: five log lines that form a plus sign. The coral line with the
bullet is the one that failed, the line ci-doctor finds for you.

The docs site serves this folder from its root (`publicDir` in
`docs/site/astro.config.mjs`), so `assets/ci-doctor-icon.svg` is `/ci-doctor-icon.svg`
there. The README links to these files directly.

## Files

| File | Use it for |
|---|---|
| `ci-doctor-logo.svg`, `ci-doctor-logo-dark.svg` | The logo with the name: README, site header, docs |
| `ci-doctor-icon.svg`, `ci-doctor-icon-dark.svg` | The mark on its own, where the name is already nearby |
| `ci-doctor-logo-animated.svg`, `ci-doctor-logo-animated-dark.svg` | The logo with the name, animated once on load: the lines print in, the failing line blinks, then it holds still. Used by the README and the docs home page. |
| `ci-doctor-icon-animated.svg`, `ci-doctor-icon-animated-dark.svg` | The mark on a loop, for loading and waiting states. The docs site draws the same animation inline (`docs/site/src/components/LogCross.astro`) so it follows the theme. |
| `ci-doctor-avatar.svg`, `ci-doctor-avatar.png` | The organization picture on GitHub, Docker Hub and social profiles (1024 px PNG). Blue fills the whole square, so a rounded-square or circle crop both look right. |
| `favicon.svg`, `favicon.ico` | Browser tabs. `favicon.svg` switches to dark colours on its own. |
| `apple-touch-icon.png` (from `apple-touch-icon.svg`) | The icon iPhones and iPads use when the site is saved to the home screen, and in Safari's favourites. iOS ignores SVG favicons. |
| `ci-doctor-card.svg`, `ci-doctor-card.png` | The docs sites' link preview (`og:image`, 1200 × 630) |
| `ci-doctor-social.png`, `matchers-social.png` (and `.svg`) | Each repo's GitHub social preview (1280 × 640), uploaded under the repo's Settings → Social preview |
| `ci-doctor-icon.png` | The mark as a 512 px PNG, for tools that don't take SVG |
| `*-black.svg`, `*-white.svg` | One-colour versions for print, stickers or busy backgrounds |

Use the `-dark` files on dark backgrounds. In Markdown, a `<picture>` element picks the
right one:

```html
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/ci-doctor-logo-dark.svg">
  <img src="assets/ci-doctor-logo.svg" alt="ci-doctor" width="420">
</picture>
```

## Colours

These are the docs site's own colours (`docs/site/src/styles/global.css`).

| Role | Light background | Dark background |
|---|---|---|
| Main blue: the long lines and "ci" | `#2563EB` | `#6098FF` |
| Soft blue: the short top and bottom lines | `#6098FF` | `#2F5FCC` |
| Coral: the failing line | `#E5484D` | `#FF6369` |
| Text: "doctor" | `#10151C` | `#E6EDF3` |

## Rules

- **Clear space:** leave at least one line's height (an eighth of the mark) empty around the
  logo.
- **Minimum size:** the mark at 16 px; the logo with the name at 24 px tall.
- **Don't** recolour the lines, change their lengths or order, add shadows or outlines,
  stretch the logo, or set "ci doctor" in another font.
- **Type:** the name is Inter Display (ExtraBold for "ci", Medium for "doctor"), converted to
  shapes, so the files don't need the font installed. Inter is under the SIL Open Font
  License, which allows use in a logo.

The animated files stay still for anyone who has turned off motion in their system
settings.
