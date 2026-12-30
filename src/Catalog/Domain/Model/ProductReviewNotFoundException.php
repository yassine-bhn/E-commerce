<?php

declare(strict_types=1);

namespace App\Catalog\Domain\Model;

final class ProductReviewNotFoundException extends \DomainException
{
    public static function forId(string $id): self
    {
        return new self(sprintf('Review "%s" was not found.', $id));
    }
}
