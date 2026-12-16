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
        $ttc = $priceHtMinor + intdiv($priceHtMinor * $vatHundredths + 5000, 10000);

        return $ttc > 0 ? $ttc : 0;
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
        $value = (float) $normalized;

        if ($value < 0) {
            $value = 0;
        }
        if ($value > 100) {
            $value = 100;
        }

        $hundredths = (int) round($value * 100);

        return $hundredths < 0 ? 0 : $hundredths;
    }
}
