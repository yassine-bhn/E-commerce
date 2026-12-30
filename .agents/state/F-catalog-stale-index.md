# Task F-catalog-stale-index

Type: bugfix
Requirement: A catalog browse with stale index hits must show the visible products.

RED: tests/Integration/Catalog/StorefrontProductSqlFallbackTest.php — testBrowseFallsBackWhenIndexHitsAreNoLongerPublic failed: 1 is not identical to 3 — docker compose exec -T app vendor/bin/phpunit tests/Integration/Catalog/StorefrontProductSqlFallbackTest.php --filter testBrowseFallsBackWhenIndexHitsAreNoLongerPublic

GREEN: tests/Integration/Catalog/StorefrontProductSqlFallbackTest.php — 8 tests, 36 assertions passed.
Local API verification: category=plomberie returned 25 items and total 408 after SQL fallback.
GATE: REVIEW pending — pull request review required.
