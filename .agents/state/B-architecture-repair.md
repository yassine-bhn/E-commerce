# Task B-architecture-repair

Type: bugfix

## RED
RED: tests/Architecture/CatalogApprovalDesignTest.php — "Failed asserting that two arrays are identical: ReclassifyProductBrandsCommand.php writes catalog_submission." — cmd: docker compose exec -T app vendor/bin/phpunit --testsuite=Architecture → FAIL
RED: tests/Architecture/SolidBoundariesTest.php — "CustomerController.php constructs with disallowed dependency CustomerProfileUserProvider." — cmd: docker compose exec -T app vendor/bin/phpunit --testsuite=Architecture → FAIL

## Fix
Route submission deletion through CatalogSubmissionDeleter and load the refreshed login user through the existing query bus.

RED: tests/Unit/Shared/Domain/Pricing/PriceCalculatorTest.php — "Failed asserting that 12000 is identical to 11999." — cmd: docker compose exec -T app vendor/bin/phpunit tests/Unit/Shared/Domain/Pricing/PriceCalculatorTest.php → FAIL

Full SOLID guard also reports ECO-001 on the VAT parser float cast. Replace with integer decimal parsing.

## Verification
- Architecture 47 tests, Contract 16, Unit 391, Integration 191, Projection 41, Functional 429 all passed.
- bin/solid-check passed with the maintained Deptrac package. PHPStan reported no errors, Deptrac reported zero violations.
- Full PHP CS Fixer dry run found zero files to fix.
- Development search index restored after functional tests.
- Composer audit reports 105 advisories across 25 locked packages, including 31 high. Dependency remediation remains separate.
- Mutation testing remains unverified because the app container lacks a coverage driver.
