<?php

declare(strict_types=1);

namespace App\Tests\Functional;

use Monolog\Handler\TestHandler;
use Symfony\Bundle\FrameworkBundle\Test\WebTestCase;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\RateLimiter\RateLimiterFactoryInterface;

/**
 * F1 (docs/fix-specs/f1-api-hardening.md) — the abuse-resistant endpoints answer
 * 429 inside their budget and logout is POST-only. The limiter state lives in the
 * shared cache, so every test resets the per-IP bucket it exercises (or uses a
 * unique login identity, which is its own key).
 */
final class ApiRateLimitingTest extends WebTestCase
{
    private const string CLIENT_IP = '127.0.0.1';

    public function testLoginThrottlingBlocksThe16thAttempt(): void
    {
        $client = static::createClient();
        $email = sprintf('throttle.%s@example.com', bin2hex(random_bytes(6)));

        for ($i = 0; $i < 15; ++$i) {
            $client->jsonRequest('POST', '/api/v1/auth/login', ['email' => $email, 'password' => 'wrong-password-1']);
            self::assertResponseStatusCodeSame(Response::HTTP_UNAUTHORIZED, "attempt $i");
        }

        $client->jsonRequest('POST', '/api/v1/auth/login', ['email' => $email, 'password' => 'wrong-password-1']);
        self::assertResponseStatusCodeSame(Response::HTTP_TOO_MANY_REQUESTS);
    }

    public function testFailedLoginIsLoggedOnTheSecurityChannel(): void
    {
        $client = static::createClient();
        $logger = self::getContainer()->get('monolog.logger.security');
        \assert($logger instanceof \Psr\Log\LoggerInterface);
        $handler = new TestHandler();
        $logger->pushHandler($handler);

        $email = sprintf('logme.%s@example.com', bin2hex(random_bytes(6)));
        $client->jsonRequest('POST', '/api/v1/auth/login', ['email' => $email, 'password' => 'wrong-password-1']);
        self::assertResponseStatusCodeSame(Response::HTTP_UNAUTHORIZED);

        self::assertTrue($handler->hasWarningThatContains('Login failed.'));
    }

    public function testForgotPasswordLimitsTheSixthRequestPerIp(): void
    {
        $client = static::createClient();
        $this->resetLimiter('password_reset');

        for ($i = 0; $i < 5; ++$i) {
            $client->jsonRequest('POST', '/api/v1/auth/forgot-password', []);
            self::assertResponseStatusCodeSame(Response::HTTP_BAD_REQUEST, "attempt $i");
        }

        $client->jsonRequest('POST', '/api/v1/auth/forgot-password', []);
        self::assertResponseStatusCodeSame(Response::HTTP_TOO_MANY_REQUESTS);
    }

    public function testReviewSubmissionLimitsTheSixthRequestPerIp(): void
    {
        $client = static::createClient();
        $this->resetLimiter('review_submission');

        for ($i = 0; $i < 5; ++$i) {
            $client->jsonRequest('POST', '/api/v1/storefront/products/1399a03/reviews', []);
            self::assertResponseStatusCodeSame(Response::HTTP_BAD_REQUEST, "attempt $i");
        }

        $client->jsonRequest('POST', '/api/v1/storefront/products/1399a03/reviews', []);
        self::assertResponseStatusCodeSame(Response::HTTP_TOO_MANY_REQUESTS);
    }

    public function testQuoteRequestLimitsTheSixthRequestPerIp(): void
    {
        $client = static::createClient();
        $this->resetLimiter('quote_request');

        for ($i = 0; $i < 5; ++$i) {
            $client->jsonRequest('POST', '/api/v1/storefront/quote-requests', []);
            self::assertResponseStatusCodeSame(Response::HTTP_BAD_REQUEST, "attempt $i");
        }

        $client->jsonRequest('POST', '/api/v1/storefront/quote-requests', []);
        self::assertResponseStatusCodeSame(Response::HTTP_TOO_MANY_REQUESTS);
    }

    public function testLogoutRejectsGet(): void
    {
        $client = static::createClient();
        $client->request('GET', '/api/v1/auth/logout');
        self::assertResponseStatusCodeSame(Response::HTTP_METHOD_NOT_ALLOWED);
    }

    private function resetLimiter(string $name): void
    {
        /** @var RateLimiterFactoryInterface $factory */
        $factory = self::getContainer()->get('limiter.'.$name);
        $factory->create(self::CLIENT_IP)->reset();
    }
}
