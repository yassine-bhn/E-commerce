<?php

declare(strict_types=1);

namespace App\Shared\Domain\Pricing;

final class PriceCalculator
{
    /**
     * Compute TTC (all taxes included) price in minor units from HT price and VAT rate.
     *
     * Half-up rounding: intdiv(x + 5000, 10000) where x = priceHtMinor * vatHundredths.
     * null VAT rate is treated as 0% for read-safety.
     */
    public static function ttcMinor(int $priceHtMinor, ?string $vatRate): int
    {
        if ($priceHtMinor <= 0) {
            return 0;
        }

        $vatHundredths = self::parseVatRate($vatRate);

        // Both the price and the parsed rate are non-negative here.
        return $priceHtMinor + intdiv($priceHtMinor * $vatHundredths + 5000, 10000);
    }

    /**
     * Compute HT (hors taxe) price in minor units from TTC price and VAT rate.
     *
     * Half-up rounding: intdiv(priceTtcMinor * 10000 + intdiv(denom, 2), denom)
     * where denom = 10000 + vatHundredths.
     */
    public static function htMinor(int $priceTtcMinor, ?string $vatRate): int
    {
        if ($priceTtcMinor <= 0) {
            return 0;
        }

        $vatHundredths = self::parseVatRate($vatRate);
        $denom = 10000 + $vatHundredths;

        return intdiv($priceTtcMinor * 10000 + intdiv($denom, 2), $denom);
    }

    public static function isPriceOnRequest(int $priceMinor): bool
    {
        return $priceMinor <= 0;
    }

    private static function parseVatRate(?string $vatRate): int
    {
        if (null === $vatRate || '' === $vatRate) {
            return 0;
        }

        $normalized = str_replace(',', '.', trim($vatRate));
        if (1 !== preg_match('/^\+?(\d*)(?:\.(\d*))?\z/', $normalized, $parts)) {
            return 0;
        }

        $whole = ltrim($parts[1], '0');
        if (strlen($whole) >= 3) {
            return 10000;
        }

        $fraction = $parts[2] ?? '';
        $hundredths = (int) str_pad(substr($fraction, 0, 2), 2, '0');
        if (isset($fraction[2]) && $fraction[2] >= '5') {
            ++$hundredths;
        }

        return (int) $whole * 100 + $hundredths;
    }
}
