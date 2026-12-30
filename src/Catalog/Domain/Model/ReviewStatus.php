<?php

declare(strict_types=1);

namespace App\Catalog\Domain\Model;

final class ReviewStatus
{
    public const string PENDING = 'pending';
    public const string APPROVED = 'approved';
    public const string REJECTED = 'rejected';

    /** @var list<string> */
    public const array NAMES = [self::PENDING, self::APPROVED, self::REJECTED];
}
