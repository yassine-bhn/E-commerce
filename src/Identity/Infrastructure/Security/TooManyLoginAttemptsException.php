<?php

declare(strict_types=1);

namespace App\Identity\Infrastructure\Security;

use Symfony\Component\Security\Core\Exception\AuthenticationException;

/**
 * F1 (docs/fix-specs/f1-api-hardening.md R1) — the login throttle is enforced inside
 * LoginAuthenticator (Symfony 8.1 ships no LoginThrottlingListener), so the failure
 * handler maps this to the 429 contract the storefront understands.
 */
final class TooManyLoginAttemptsException extends AuthenticationException
{
    public function __construct(
        public readonly int $retryAfterSeconds,
    ) {
        parent::__construct(sprintf('Too many login attempts. Retry after %d second(s).', $retryAfterSeconds));
    }
}
