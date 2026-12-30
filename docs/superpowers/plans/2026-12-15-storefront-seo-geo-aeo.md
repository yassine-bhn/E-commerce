# Storefront SEO, GEO and AEO Implementation Plan

**Goal:** Improve organic discovery and eligibility for AI-generated answers while preserving the Zidane Energie storefront UI and existing shopping features.

**Architecture:** Keep the Next.js Pages Router and Symfony CQRS backend. Render search metadata and structured data with the existing server-rendered storefront; use public catalog read models for discovery. Introduce a small public sitemap feed only if the current paginated APIs cannot efficiently provide all eligible URLs.

**Tech stack:** Next.js 15, React, TypeScript, Symfony 8.1, PostgreSQL 16, Doctrine DBAL, Docker Compose, PHPUnit and Playwright.

## Global constraints

- Preserve visual design, navigation, cart, checkout, account, admin, search, filters, reviews and WhatsApp behavior.
- Follow backend AGENTS.md, TDD-001/002, QRY-001, EVT-002, ECO-001, INF-001/002/003 and SOLID gate integrity. Run PHP and Composer only through `docker compose exec app …`.
- Public metadata must use real published data. Never expose private customer, supplier or admin fields.
- Use a configured public HTTPS site origin for canonical URLs, independent of the backend API origin. Confirm the production domain before deployment.
- GEO means generative engine optimization here. Also retain accurate Tunisia-related business information for local searches. No ranking or AI citation guarantees.
- No new UI, SEO plugin, paid service, redesign, or fabricated reviews, prices, locations or delivery promises is required.

## Current findings

- Frontend: `pages/[[...slug]].tsx` resolves all routes with `getServerSideProps`. It currently emits a mostly generic title and description. Route files define `head` functions, but `src/lib/next-router-compat.tsx` only stores them and the page does not render them.
- Product and category loaders already fetch data on the server. Product loader currently turns every product fetch failure into a 404, and category paths with extra segments can resolve to the same page.
- Backend: `StorefrontProductController` exposes published product list and slug endpoints. `StorefrontProductView::toApi()` includes name, brand, reference, category, description, image, price, currency, stock and review counts. Verify visibility rules before exposing sitemap entries.
- FAQ uses `getFaq()` and an existing accordion. Frontend uses Pages Router, so App Router metadata conventions do not apply.

## Task 1 — Establish baseline and URL policy

**Files:** Frontend `pages/[[...slug]].tsx`, `src/routes/boutique.$category.tsx`, `src/routes/produit.$slug.tsx`; frontend `e2e/tests/` (new SEO tests).

- [ ] Capture current desktop/mobile screenshots and run existing storefront smoke tests for browse, product, cart and checkout.
- [ ] Add tests for canonical paths, valid product/category routes, invalid extra segments and unknown slugs.
- [ ] Define indexable routes as home, published product and category pages, approved promotions landing if useful, FAQ, about and contact. Mark admin, account, login, reset, cart, checkout, favorites, tracking and internal search noindex.
- [ ] Treat tracking parameters as noncanonical. Keep meaningful pagination crawlable with distinct self-canonicals; initially noindex arbitrary filter/sort combinations. Review subcategory demand before choosing indexable landing URLs.

## Task 2 — Render server-side metadata

**Files:** Frontend `pages/[[...slug]].tsx`, `src/lib/next-router-compat.tsx`; create `src/lib/seo/metadata.ts` and `src/components/seo/SeoHead.tsx`.

- [ ] Write tests for route-specific titles, descriptions, canonical URLs, robots and social tags in initial HTML and after client navigation.
- [ ] Define a typed route-head result and map existing route `head({ loaderData })` output to Next `Head`. Emit one title and description per page, Open Graph and Twitter tags, absolute canonical and social image URLs.
- [ ] Use `NEXT_PUBLIC_SITE_URL` for the public origin, validated for production. Build URLs with encoded path segments. Prefer product name and brand for titles; use concise real descriptions with fallback text.
- [ ] Ensure unknown slugs return HTTP 404, malformed extra path segments return 404, and backend outages produce a server error rather than a false 404. Preserve current UI components.

## Task 3 — Add truthful structured data

**Files:** Create frontend `src/lib/seo/structured-data.ts` and `src/components/seo/JsonLd.tsx`; integrate in `pages/[[...slug]].tsx` using loader data and route identity.

- [ ] Test JSON-LD serialization, including escaping `<` in catalog text to prevent script injection.
- [ ] Emit Product and BreadcrumbList on product pages using visible name, brand, reference, description and absolute images. Emit Offer only for a real published price and supported availability mapping. Convert minor units using the actual currency scale; omit offers for price-on-request products.
- [ ] Include aggregate ratings only when supported by genuine published reviews and matching visible values. Do not invent GTINs or seller data.
- [ ] Emit Organization and WebSite on the home page with verified details. Add breadcrumbs for categories where hierarchy is known. Keep FAQ answers in existing accessible HTML; FAQPage markup is optional and Google rich results have limited eligibility.
- [ ] Validate rendered examples with a structured-data validator and Google Rich Results Test after deployment.

## Task 4 — Publish crawl discovery

**Files:** Frontend create `pages/robots.txt.ts` and `pages/sitemap.xml.ts`; create `src/lib/seo/sitemap.ts`. Backend if needed create a query DTO in `src/Catalog/Application/Query/`, DBAL handler in `src/Catalog/Infrastructure/ReadModel/` and public HTTP endpoint in `src/Catalog/Infrastructure/Http/`.

- [ ] Test robots and XML responses, escaping, pagination and exclusion of unpublished products and private URLs.
- [ ] Generate a sitemap from public categories and all visible product slugs, traversing API pages until complete. Avoid loading full product records for large catalogs. If needed, add a bounded cursor-paginated DBAL-only feed with a query.bus handler, visibility checks and contract tests.
- [ ] Split into sitemap indexes when exceeding 50,000 URLs or 50 MB uncompressed. Include lastmod only when a reliable content modification time exists.
- [ ] Serve robots.txt with the sitemap URL and avoid blocking indexable pages. Use noindex for private utility pages, retain authentication for protected data, and never treat robots.txt as access control.
- [ ] Add appropriate cache headers and bounded refresh; test publication/unpublication and backend failure without silently publishing a partial sitemap.

## Task 5 — Improve answer extraction and internal discovery

**Files:** Frontend `src/routes/produit.$slug.tsx`, `src/routes/boutique.$category.tsx`, `src/routes/faq.tsx`, `src/components/site/Crumbs.tsx`, `src/components/site/Listing.tsx`.

- [ ] Verify product names, descriptions, specifications, prices and stock appear in initial HTML. Preserve existing tabs and layout; use semantic headings and descriptive image alt text.
- [ ] Check category and product links resolve to actual anchors and ensure paginated listings expose crawlable next/previous URLs. Keep interactive filters and existing navigation behavior.
- [ ] Keep FAQ questions and answers server-rendered in the existing accordion. Use clear, verified answers about delivery, payment and returns when available. Avoid hidden keyword text or mass-generated pages.
- [ ] Test keyboard navigation and existing interactions after semantic changes. Verify text and structured data agree.

## Task 6 — Verify and release

**Files:** Frontend `e2e/tests/` and existing Playwright configuration; backend `tests/Architecture/` and relevant `tests/Functional/`, `tests/Integration/` if backend changes are needed.

- [ ] Run frontend `yarn typecheck`, `yarn lint`, `yarn build` and `yarn test:e2e` against the configured backend.
- [ ] Run backend tests and gates via Docker Compose, including `docker compose exec app vendor/bin/phpunit`, PHPStan, Deptrac, and applicable TDD/SOLID gates. Follow recorded RED/GREEN cycles for backend production changes.
- [ ] Inspect raw HTML and status codes for home, product, category, FAQ, search, account and missing product URLs. Verify sitemap completeness, canonicals, robots, and no duplicate metadata.
- [ ] Compare visual snapshots and exercise cart, checkout, filters, login, reviews and WhatsApp links. Verify no private data appears in public HTML or JSON-LD.
- [ ] Deploy with the real HTTPS origin, verify Search Console ownership and submit the sitemap. Monitor indexing, organic landing traffic, Core Web Vitals and available AI-search reporting over subsequent weeks. Keep a rollback to the previous frontend release.

## References

- [Google ecommerce SEO guidance](https://developers.google.com/search/docs/specialty/ecommerce)
- [Google generative AI search guidance](https://developers.google.com/search/docs/fundamentals/ai-optimization-guide)
- [Google merchant listing structured data](https://developers.google.com/search/docs/appearance/structured-data/merchant-listing)
- [Next.js Pages Router server-side rendering](https://nextjs.org/docs/pages/building-your-application/data-fetching/get-server-side-props)
