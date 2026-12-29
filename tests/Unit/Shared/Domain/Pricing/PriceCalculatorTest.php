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
        yield 'maximum with fraction is capped' => ['100.01', 20000];
        yield 'leading zeros' => ['000019.5', 11950];
        yield 'surrounding whitespace' => ['  19.5  ', 11950];
        yield 'invalid suffix' => ['19.5abc', 10000];
        yield 'empty' => ['', 10000];
        yield 'one decimal place' => ['7.5', 10750];
        yield 'fractional percent' => ['0.5', 10050];
    }

    #[DataProvider('priceBoundaries')]
    public function testTtcRoundsTaxHalfUp(int $price, ?string $rate, int $expected): void
    {
        self::assertSame($expected, PriceCalculator::ttcMinor($price, $rate));
    }

    /** @return iterable<string, array{int, ?string, int}> */
    public static function priceBoundaries(): iterable
    {
        yield 'negative price' => [-10000, '19', 0];
        yield 'zero price' => [0, '19', 0];
        yield 'below half' => [1, '49.99', 1];
        yield 'at half' => [1, '50', 2];
        yield 'above half' => [1, '50.01', 2];
    }

    #[DataProvider('htPrices')]
    public function testHtRoundsHalfUp(int $price, ?string $rate, int $expected): void
    {
        self::assertSame($expected, PriceCalculator::htMinor($price, $rate));
    }

    /** @return iterable<string, array{int, ?string, int}> */
    public static function htPrices(): iterable
    {
        yield 'negative price' => [-10000, '19', 0];
        yield 'zero price' => [0, '19', 0];
        yield 'half unit' => [3, '100', 2];
        yield 'no tax' => [123, null, 123];
        yield 'large untaxed price' => [10000, null, 10000];
    }

    #[DataProvider('priceOnRequestValues')]
    public function testPriceOnRequestForNonPositivePrices(int $price, bool $expected): void
    {
        self::assertSame($expected, PriceCalculator::isPriceOnRequest($price));
    }

    /** @return iterable<string, array{int, bool}> */
    public static function priceOnRequestValues(): iterable
    {
        yield 'negative' => [-1, true];
        yield 'zero' => [0, true];
        yield 'positive' => [1, false];
    }

    public function testInvalidVatRateLeavesLargePriceUnchanged(): void
    {
        self::assertSame(1000000, PriceCalculator::ttcMinor(1000000, 'invalid'));
    }

    public function testVatRateJustBelowAHalfHundredthRoundsDown(): void
    {
        self::assertSame(11999, PriceCalculator::ttcMinor(10000, '19.994999999999999999999999999'));
    }
}
