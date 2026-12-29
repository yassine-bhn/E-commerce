<?php

declare(strict_types=1);

namespace App\Tests\Functional;

use PHPUnit\Framework\Attributes\Test;
use Symfony\Bundle\FrameworkBundle\Test\WebTestCase;

final class StorefrontSitemapTest extends WebTestCase
{
    #[Test]
    public function itExposesThePublicSitemapFeed(): void
    {
        $client = static::createClient();
        $client->request('GET', '/api/v1/storefront/sitemap/products');

        self::assertResponseIsSuccessful();
    }

    #[Test]
    public function itRejectsAnEmptyCursor(): void
    {
        $client = static::createClient();
        $client->request('GET', '/api/v1/storefront/sitemap/products?after=');

        self::assertResponseStatusCodeSame(400);
    }
}
