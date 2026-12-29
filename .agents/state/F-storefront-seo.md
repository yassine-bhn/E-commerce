# Task F-storefront-seo
Type: feature
Started: 2026-12-15
Requirement: Public catalog sitemap feed for storefront SEO.

## Gates
GATE: PLAN ok — 2026-12-15 — orchestrator
GATE: RED ok — 2026-12-15 — orchestrator

## RED record
RED: tests/Functional/StorefrontSitemapTest.php — "Failed asserting that the Response is successful (HTTP 404 Not Found)." — cmd: docker compose exec -T app vendor/bin/phpunit tests/Functional/StorefrontSitemapTest.php → FAIL
ATTEMPTS: 1

## Human approvals
None required for read-only public catalog feed.

## Verification and review
GATE: GREEN ok — 2026-12-29T21:33:13Z — implementer
GATE: REFACTOR ok — 2026-12-29T21:33:13Z — refactorer
GATE: SPEC-TESTS ok — 2026-12-29T21:33:13Z — orchestrator
GATE: REVIEW ok — 2026-12-29T21:33:13Z — orchestrator
GATE: FIXES ok — 2026-12-29T21:33:13Z — orchestrator
GATE: DONE blocked — 2026-12-29T21:33:13Z — orchestrator

Focused sitemap and visibility tests passed (8 tests, 19 assertions). Changed-file PHPStan and CS checks passed before final test-name formatting. Deptrac reported zero violations.
Full backend gates remain blocked by existing architecture and PHPStan findings in CustomerController, ReclassifyProductBrandsCommand and ApiRateLimitingTest. Full Integration, Functional and Contract suites also reported failures in existing catalog, ordering, identity and payment tests. Unit and Projection passed.

Mutation testing could not run because the app container has no pcov, phpdbg or Xdebug coverage driver. Changed PHP files pass CS formatting and focused PHPStan.
