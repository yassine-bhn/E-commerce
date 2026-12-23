<?php

declare(strict_types=1);

namespace App\Catalog\Domain\Model;

/**
 * A product needs at least one picture before it can be approved: without one it stays in the
 * review queue (and invisible to customers) until an admin attaches a photo.
 */
final class ProductImageRequiredException extends \DomainException
{
    public static function forSlug(string $slug): self
    {
        return new self(sprintf(
            'The product "%s" has no image: add at least one photo before approving it.',
            $slug,
        ));
    }
}
