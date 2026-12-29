<?php

declare(strict_types=1);

namespace App\Tests\Unit\Shared\Domain\Pricing;

use App\Shared\Domain\Pricing\PriceCalculator;
use PHPUnit\Framework\Attributes\DataProvider;
use PHPUnit\Framework\TestCase;

final class PriceCalculatorTest extends TestCase
{
    #[DataProvider('vatRates')]
    public function testVatRatesUseIntegerHundredths(?string $rate, int $expected): void
    {
        self::assertSame($expected, PriceCalculator::ttcMinor(10000, $rate));
    }

    /** @return iterable<string, array{?string, int}> */
    public static function vatRates(): iterable
    {
        yield 'missing' => [null, 10000];
        yield 'comma' => ['19,50', 11950];
        yield 'half up' => ['19.995', 12000];
        yield 'negative' => ['-2', 10000];
        yield 'above maximum' => ['150', 20000];
    }

    public function testVatRateJustBelowAHalfHundredthRoundsDown(): void
    {
        self::assertSame(11999, PriceCalculator::ttcMinor(10000, '19.994999999999999999999999999'));
    }
}
