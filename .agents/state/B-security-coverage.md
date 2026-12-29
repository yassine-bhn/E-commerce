# Task B-security-coverage

Type: dependency maintenance and behavior-preserving refactor

## Findings
- Locked Composer dependencies initially reported 105 advisories, including 31 high.
- The regular app image lacked a coverage driver.
- Focused pricing mutation runs initially scored 73%, then 88% MSI.

## Verification
- Targeted dependency updates reduced the locked Composer audit to zero advisories.
- The isolated Xdebug image ran Infection on PriceCalculator with 96% MSI and 100% mutation code coverage.
- Pricing boundary tests passed before and after the behavior-preserving simplification.
- All six PHPUnit suites, the SOLID gate, and the formatting check passed.
- The full mutation suite has not been run.
