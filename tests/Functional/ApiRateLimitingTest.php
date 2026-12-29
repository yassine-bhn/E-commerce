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
        $client = $this->clientWithFreshLimits();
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
        $client = $this->clientWithFreshLimits();
        $logger = self::getContainer()->get('monolog.logger.security');
        \assert($logger instanceof \Monolog\Logger);
        $handler = new TestHandler();
        $logger->pushHandler($handler);

        $email = sprintf('logme.%s@example.com', bin2hex(random_bytes(6)));
        $client->jsonRequest('POST', '/api/v1/auth/login', ['email' => $email, 'password' => 'wrong-password-1']);
        self::assertResponseStatusCodeSame(Response::HTTP_UNAUTHORIZED);

        self::assertTrue($handler->hasWarningThatContains('Login failed.'));
    }

    public function testForgotPasswordLimitsTheSixthRequestPerIp(): void
    {
        $client = $this->clientWithFreshLimits();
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
        $client = $this->clientWithFreshLimits();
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
        $client = $this->clientWithFreshLimits();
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
        $client = $this->clientWithFreshLimits();
        $client->request('GET', '/api/v1/auth/logout');
        self::assertResponseStatusCodeSame(Response::HTTP_METHOD_NOT_ALLOWED);
    }

    private function clientWithFreshLimits(): \Symfony\Bundle\FrameworkBundle\KernelBrowser
    {
        $client = static::createClient();
        /** @var \Symfony\Contracts\Cache\CacheInterface&\Psr\Cache\CacheItemPoolInterface $pool */
        $pool = static::getContainer()->get('cache.rate_limiter');
        $pool->clear();

        return $client;
    }

    private function resetLimiter(string $name): void
    {
        /** @var RateLimiterFactoryInterface $factory */
        $factory = self::getContainer()->get('limiter.'.$name);
        $factory->create(self::CLIENT_IP)->reset();
    }
}
