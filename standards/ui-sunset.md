# Standard: UI components (Sunset UI)

Source: the Sunset UI getting-started docs (pasted 2026-12-11). Every React app builds its UI from `{{SUNSET_PKG}}`.

## Rules (MUST)
- All UI comes from `{{SUNSET_PKG}}`. Don't add another component kit (MUI, AntD, Chakra, Bootstrap, Mantine, Headless UI), another icon set, or copied shadcn source (`components/ui/*`). Don't copy Sunset's own source into the app.
- **Sunset components can't be restyled.** Never pass `className`, `style`, `asChild` or `render` to a Sunset component; they're dropped anyway. For spacing, wrap it in your own element: `<div className="mt-4"><Button>Save</Button></div>`.
- Layout uses `Page`, `PageHeader`, `Section`, `Grid` + `GridItem` (12 columns, `span`, `spanMd`, `spanLg`) and `Stack` (`direction`, `gap`, `align`, `justify`, `wrap`). Don't set `gap` on your own elements.
- Don't hard-code colours (hex, `rgb()`) in JSX. For your own status markers, read the tokens with `var(...)`: `--sunset-status-success|warning|info` (plus `-foreground`, `-subtle`, `-subtle-foreground`), `--sunset-destructive`, `--sunset-destructive-subtle`. Never set a `--sunset-*` or `--sn-*` variable.
- No Tailwind arbitrary values (`w-[13px]`) in your own classes.
- Use the default theme only. Don't import the lime, outfit or violet theme files.
- Controlled props always come with their handler: `checked`+`onCheckedChange`, `value`+`onValueChange`, `open`+`onOpenChange`, `pressed`+`onPressedChange`. Otherwise use `defaultChecked`, `defaultValue` or `defaultOpen`.
- Never put your own `<button>`, `<a>`, `<input>` or `<select>` inside a `*Trigger`. Use a Sunset `Button` or plain text or icon content.
- No dialog inside a dialog, no drawer inside a drawer.

## Setup (once per app)
1. `.npmrc` in the project (committed): `{{SUNSET_SCOPE}}:registry={{NPM_REGISTRY}}`. The personal token goes only in `~/.npmrc` (`//<registry host>/:_authToken=...`), **never in the repo**. CI logs in to the registry with a repo secret (e.g. `SUNSET_NPM_TOKEN`); never commit it.
2. Install: `npm install {{SUNSET_PKG}} recharts` (peer deps: react and react-dom 19.2+, recharts 3.8+).
3. At the entry point (Next.js root layout or Vite `main.tsx`), once:
```ts
import "{{SUNSET_PKG}}/styles.css"
import "{{SUNSET_PKG}}/base.css"
```
4. Wrap the app once in `SunsetProvider`. Without it, dialogs, menus and selects **throw in development and blank the page**.

Next.js App Router: Sunset's lint rule `sunset/require-provider` requires `SunsetProvider` **rendered directly in `app/layout.tsx`**, but `navigate` needs a client component. So nest two providers (verified with lint, test and build on 0.18.0):
```tsx
// app/layout.tsx (server component)
import { SunsetProvider } from "{{SUNSET_PKG}}/sunset-provider"
import "{{SUNSET_PKG}}/styles.css"
import "{{SUNSET_PKG}}/base.css"
import { Providers } from "./providers"
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return <html lang="en"><body><SunsetProvider theme="light" canvas><Providers>{children}</Providers></SunsetProvider></body></html>
}
// app/providers.tsx
"use client"
import { useRouter } from "next/navigation"
import { SunsetProvider } from "{{SUNSET_PKG}}/sunset-provider"
export function Providers({ children }: { children: React.ReactNode }) {
  const router = useRouter()
  return <SunsetProvider navigate={(href) => router.push(href)}>{children}</SunsetProvider>
}
```
Don't use `next/font/google` (Geist): Sunset loads its own fonts.
React Router: the same, with `const navigate = useNavigate()` from `"react-router"`, rendered inside the router.

`theme`: `"light"` (default), `"dark"` or `"system"`. If the app has its own theme switch, pass its resolved value.

## Imports
- `import { Button, Input, Card } from "{{SUNSET_PKG}}"`
- In Next.js App Router pages, prefer one entry point per component (the main entry ships every component): `import { Button } from "{{SUNSET_PKG}}/button"`, `import { SunsetProvider } from "{{SUNSET_PKG}}/sunset-provider"`. File names are kebab-case.

## Layout props (the only styling knobs)
Stack: direction, gap, align, justify, wrap · Grid: gap · GridItem: span, spanMd, spanLg (1–12) · Button: fullWidth, square, noHover, href · Input: size (default, sm) · SelectTrigger, ComboboxInput: fullWidth · Avatar: shape, size · Card: size (default, sm) · SheetContent, DrawerContent: size (sm to full) · DropdownMenuContent: width · ScrollArea, CarouselContent: height, maxHeight · ChartContainer: height, minHeight · Carousel: itemsPerView · SidebarProvider: width, widthIcon, widthMobile · SidebarMenuButton: variant="highlighted".

Links: `Button href`, `BreadcrumbLink`, `PaginationLink` and the other link components render real `<a href>`, and go through the router via the provider's `navigate`.

## Exact component APIs (read these first)
When the package is installed, the full docs live in the repo:
- `node_modules/{{SUNSET_PKG}}/agents/sunset-full.md`: every guide and component API
- `node_modules/{{SUNSET_PKG}}/agents/components/<component>.md`: one file per component
The factory adds the relevant component files to each UI task automatically.

## Lint (the package ships its own rules; use them as a gate)
```js
// eslint.config.mjs
import sunset from "{{SUNSET_PKG}}/eslint"
import tseslint from "typescript-eslint"
export default [{ files: ["**/*.{jsx,tsx}"], languageOptions: { parser: tseslint.parser }, ...sunset.configs.recommended }]
```
It catches: no-seal-bypass, no-raw-color, no-arbitrary-values, no-token-override, no-foreign-ui-imports, require-provider, controlled-pair, trigger-child and overlay-stacking.

## Tests
Sunset works in jsdom (Vitest needs nothing). Wrap a test in `SunsetProvider` when it opens a dialog, menu or select. For Jest: `transformIgnorePatterns: ["/node_modules/(?!({{SUNSET_PKG}}|@shadcn/react)/)"]`.

## Colour tokens (read with `var()`, never set)
Use these for your own elements: a status dot, a row tint, a chart series, a page section. Never invent hex values.
- Surfaces and text: `--sunset-background`, `--sunset-foreground`, `--sunset-card`, `--sunset-card-foreground`, `--sunset-muted`, `--sunset-muted-foreground`, `--sunset-border`, `--sunset-border-strong`
- Brand: `--sunset-primary`, `--sunset-primary-foreground`, `--sunset-primary-text` (blue text on light backgrounds), `--sunset-accent`, `--sunset-accent-foreground`, `--sunset-secondary`, `--sunset-secondary-foreground`
- Status: `--sunset-status-success|warning|info` with `-foreground`, `-subtle`, `-subtle-foreground`; errors: `--sunset-destructive`, `--sunset-destructive-subtle`
- Charts (recharts series): `--sunset-chart-1` … `--sunset-chart-5`
- Badges: use the `Badge` component's variants; don't build your own from `--sunset-badge-*`.

Accessibility: for apps that need WCAG 2.2 AA boundaries, set `contrast="aa"` once on `SunsetProvider`. Never pick different colours yourself.

## Elevation and stacking (from Tokens, 0.18.0; the older Elevation page saying there are no tokens is out of date)
- Shadows: `var(--sunset-elevation-0)` (none) through `var(--sunset-elevation-4)`. Tailwind `shadow-sm` to `shadow-xl` inside Sunset map to levels 1 to 4. Never write your own box-shadow values. For a raised surface, use `Card`.
- z-index: Sunset overlays use `--sunset-z-modal`, `--sunset-z-popover`, `--sunset-z-dropdown` and `--sunset-z-tooltip` (50), and sticky TopBar and Sidebar use `--sunset-z-sticky` (10). Your own modal goes above them with `z-index: calc(var(--sunset-z-tooltip) + 1)`. Never use magic numbers like 9999.

## Page layout
- Build each page from `Page` (a centred column with max width and side padding), then `PageHeader` (title, description, actions), then `Section` blocks. Inside them use `Grid`/`GridItem` (12 columns; `spanMd` from 48rem, `spanLg` from 64rem) and `Stack` for rows and columns.
- Mobile breakpoint: 768px. Below it `useIsMobile()` is true and the Sidebar opens as a sheet. Don't add your own breakpoint logic for the sidebar.
- The canvas is `--sunset-background`; surfaces such as `Card` are `--sunset-card`. When Sunset owns the whole page, pass `canvas` on `SunsetProvider` so `<html>` gets the same background and colour scheme.

## Icons
- Use only **Phosphor** (`@phosphor-icons/react`) plus Sunset's own AI icons (`AiThinkingIcon`, `AiToolUseIcon`, `AiCitationIcon`, `AiSourceIcon`, `AiAgentIcon`, `AiHandoffIcon`, `AiVoiceIcon`, `AiInterruptIcon`, `AiRegenerateIcon`, `AiBranchIcon`, `AiMemoryIcon`, `AiContextIcon`, all imported from `{{SUNSET_PKG}}`). No other icon set (no lucide, react-icons, heroicons or fontawesome).
- **Picture icons** (anything that shows a thing: chart, user, folder, bell, download) use `weight="duotone"`. **Glyphs** (check, plus, minus, x, carets, arrows, chevrons, dots, spinner) use the default weight. Never `thin`, `light` or `fill`.
- Inside a Sunset component, don't pass `size`; the component sizes it. On its own inline: `size={16}`; a list row or card header: `size={20}`.
- Icons take `currentColor`. Colour one only to carry meaning, with a status token. Never a hex value.
- An icon-only button: `<Button square aria-label="Delete row"><Trash weight="duotone" /></Button>`.
- Status components (Alert, Badge, Banner) bring their own icon; don't add one.
- Empty and end states: `<Illustration name="no-data" />` (or `no-results`, `error`, `offline`, `first-run`, `done`) in an `Empty` media slot, one per screen.

## Motion (only for motion you add yourself)
- Durations: `var(--sunset-duration-fast)` (120ms: hover, press, focus), `var(--sunset-duration-base)` (200ms: state change, a popover opening), `var(--sunset-duration-slow)` (320ms: drawer, sidebar, panel). Easing: `var(--sunset-ease-standard)` for most transitions, `var(--sunset-ease-emphasised)` for things arriving. No other values.
- Animate only opacity and transform. A thing entering goes from opacity 0 and scale 95%. Exits are shorter than enters.
- Nothing moves on first load except a loading state. No looping motion while the page is at rest.
- Stagger lists 50–70ms per item, at most 5 items. The container opens first, then its content.
- Wrap your own motion in `@media (prefers-reduced-motion: no-preference)`.

## Radius
For your own wrappers, read the tokens. Never write pixel radii: `var(--sunset-radius-sm)` 4px, `-md` 8px, `-lg` (= `--sunset-radius`) 12px, `-xl` 16px, `-2xl` 20px, `-3xl` 24px, `-4xl` 28px, `--sunset-radius-card` 24px. For a card, use `Card`, not a styled div.

## Spacing
**Content gap is always `--sunset-space-3` (12px)**: card to card, row to row, and from the content edge to the first card. `Grid`, `StatCardRow`, a row `Stack` of cards, `Page`, `Section` and `SidebarInset` already apply it, so never set your own.
Seven steps: `--sunset-space-1` (0.25rem), `-2` (0.5rem), `-3` (0.75rem), `-4` (1rem), `-6` (1.5rem), `-8` (2rem), `-12` (3rem). `Stack` and `Grid` take the step number as their gap: `<Stack gap={4}>` means `--sunset-space-4`. Only 1, 2, 3, 4, 6, 8 and 12 exist. Put space between blocks with `Stack`, `Grid` or `Section`. Never set `gap` on your own elements.

## SunsetProvider props
`theme` ("light" | "dark" | "system"), `canvas` (Sunset owns the whole page: paints html and body), `background={false}` (inside a page that keeps its own background), `contrast="aa"` (public, regulated or audited products: WCAG 2.2 AA), `navigate` (router push), `resolveHref` (base path), `storageKey` (remembers the ThemeToggle choice). Hooks: `useSunsetTheme()`, `useSetSunsetTheme()`, `useSunsetPortalContainer("MyModal")` (your own modal library's container prop). Default for a new full app: `<SunsetProvider theme="light" canvas navigate={...}>`.

## Typography
- Sunset ships and loads its own fonts: Sunset Inter (body), Sunset Urbanist (headings), Sunset Geist Mono (code). **Don't add Google Fonts or other font-family values.** Read `var(--sunset-font-heading)`, `var(--sunset-font-inter)` or `var(--sunset-font-geist-mono)` if you have to.
- base.css styles your plain `h1`–`h6`, `p`, `ol`, `ul` and `blockquote` inside the provider. Use semantic tags and don't restyle them. Lists only get bullets inside `.sunset-prose`.
- For your own text sizes, read the type roles: `var(--sunset-text-display|h1|h2|h3|h4|body-lg|body|body-sm|caption|code)`. Component text sizes are internal.

## Quick API reference (fallback when node_modules docs are missing)
**Button**: `import { Button } from "{{SUNSET_PKG}}"`
- `variant`: `"default"` (filled primary), `"secondary"`, `"primary-outline"`, `"ghost"`, `"destructive"`, `"outline-destructive"`, `"link"`, `"link-muted"`, `"link-destructive"`. There is **no** `"primary"`, `"danger"` or `"outline"`.
- `size`: `"xsmall"` (24px), `"small"`, `"compact"`, `"medium"` (default, 40px), `"comfortable"`, `"large"`. There is no `"sm"`, `"lg"` or `"icon"`.
- `loading` (spinner, ignores clicks), `disabled` (does nothing), `unavailable` (faded but clickable, explains why), `pressed` (toggle state), `href` + `target` (renders `<a>`), `fullWidth`, `square` (icon-only, needs `aria-label`), `trailing` (count, shortcut or chevron at the end), `wrap`, `noHover`.
- `<Button variant="destructive" loading={saving} onClick={remove}>Delete</Button>` · `<Button square aria-label="Settings"><Gear weight="duotone" /></Button>`
