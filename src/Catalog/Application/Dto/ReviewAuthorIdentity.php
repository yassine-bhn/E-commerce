<?php

declare(strict_types=1);

namespace App\Catalog\Application\Dto;

final readonly class ReviewAuthorIdentity
{
    public function __construct(
        public string $name,
        public string $email,
    ) {
    }
}
