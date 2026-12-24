<?php

declare(strict_types=1);

namespace App\Tests\Functional;

use App\Identity\Infrastructure\Security\CustomerUser;
use Doctrine\DBAL\ArrayParameterType;
use Doctrine\DBAL\Connection;
use Symfony\Bundle\FrameworkBundle\KernelBrowser;
use Symfony\Bundle\FrameworkBundle\Test\WebTestCase;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Uid\Uuid;

/**
 * A product must carry at least one image before it can be approved or shown on the storefront:
 * without one it stays in the approval queue until an admin attaches a photo and approves it.
 */
final class ProductImageRequiredTest extends WebTestCase
{
    private const string CATEGORY = 'sanitaires';

    /** @var list<string> */
    private array $productSlugs = [];
    /** @var list<string> */
    private array $userIds = [];

    private ?Connection $connection = null;

    protected function tearDown(): void
    {
        if ([] !== $this->productSlugs) {
            $this->db()->executeStatement(
                'DELETE FROM storefront_product_view WHERE slug IN (:v)',
                ['v' => $this->productSlugs],
                ['v' => ArrayParameterType::STRING],
            );
            $this->db()->executeStatement(
                'DELETE FROM catalog_submission WHERE slug IN (:v)',
                ['v' => $this->productSlugs],
                ['v' => ArrayParameterType::STRING],
            );
            $this->db()->executeStatement(
                'DELETE FROM catalog_audit_log WHERE target_slug IN (:v)',
                ['v' => $this->productSlugs],
                ['v' => ArrayParameterType::STRING],
            );
        }

        if ([] !== $this->userIds) {
            $this->db()->executeStatement(
                'DELETE FROM customer_profile WHERE id IN (:v)',
                ['v' => $this->userIds],
                ['v' => ArrayParameterType::STRING],
            );
        }

        $this->connection = null;
        $this->productSlugs = [];
        $this->userIds = [];
        parent::tearDown();
    }

    public function testProductWithoutImageStaysInApprovalUntilPhotoIsAddedAndApproved(): void
    {
        $adminClient = $this->clientFor($this->createUser('ROLE_ADMIN'));
        $superClient = $this->clientFor($this->createUser('ROLE_SUPER_ADMIN'));

        $slug = $this->uniqueSlug('img-req');

        // 1. Admin creates a product without an image -> 201, stays PENDING_APPROVAL.
        $adminClient->jsonRequest('POST', '/api/v1/admin/catalog/products', $this->productPayload($slug, ''));
        self::assertSame(Response::HTTP_CREATED, $this->responseStatus($adminClient));
        $this->productSlugs[] = $slug;

        self::assertSame('PENDING_APPROVAL', $this->storedStatus($slug));

        // Approval queue reports image: null while the product has no picture.
        $superClient->request('GET', '/api/v1/admin/catalog/submissions/products?status=pending_approval&q='.$slug);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        $queueBefore = $this->json($superClient);
        self::assertIsArray($queueBefore['items'] ?? null);
        self::assertCount(1, $queueBefore['items']);
        self::assertIsArray($queueBefore['items'][0] ?? null);
        self::assertArrayHasKey('image', $queueBefore['items'][0]);
        self::assertNull($queueBefore['items'][0]['image']);

        // 2. Storefront never shows it.
        $superClient->request('GET', '/api/v1/storefront/products/'.$slug);
        self::assertSame(Response::HTTP_NOT_FOUND, $this->responseStatus($superClient));

        // 3. Super admin cannot approve it while it has no image -> 422 product-image-required.
        $superClient->jsonRequest('POST', '/api/v1/admin/catalog/submissions/products/'.$slug.'/approve');
        self::assertSame(Response::HTTP_UNPROCESSABLE_ENTITY, $this->responseStatus($superClient));
        $error = $this->json($superClient);
        self::assertSame('product-image-required', $error['code'] ?? null);
        self::assertSame('PENDING_APPROVAL', $this->storedStatus($slug));

        // 4. Cannot be published while unapproved -> 409.
        $superClient->jsonRequest('PATCH', '/api/v1/admin/catalog/products/'.$slug.'/publication', ['published' => true]);
        self::assertSame(Response::HTTP_CONFLICT, $this->responseStatus($superClient));

        // 5. Super admin editing without adding an image does NOT auto-approve it.
        $superClient->jsonRequest('PUT', '/api/v1/admin/catalog/products/'.$slug, $this->productPayload($slug, ''));
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        self::assertSame('PENDING_APPROVAL', $this->storedStatus($slug));

        // 6. Admin attaches a photo -> still PENDING_APPROVAL until approved.
        $adminClient->jsonRequest('PUT', '/api/v1/admin/catalog/products/'.$slug, $this->productPayload($slug, '/uploads/products/photo.jpg'));
        self::assertSame(Response::HTTP_OK, $this->responseStatus($adminClient));
        self::assertSame('PENDING_APPROVAL', $this->storedStatus($slug));

        // Approval queue and detail now expose the attached image so the reviewer UI sees it.
        $superClient->request('GET', '/api/v1/admin/catalog/submissions/products?status=pending_approval&q='.$slug);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        $queueAfter = $this->json($superClient);
        self::assertIsArray($queueAfter['items'] ?? null);
        self::assertCount(1, $queueAfter['items']);
        self::assertIsArray($queueAfter['items'][0] ?? null);
        self::assertSame('/uploads/products/photo.jpg', $queueAfter['items'][0]['image'] ?? null);

        $superClient->request('GET', '/api/v1/admin/catalog/submissions/products/'.$slug);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        $detailAfter = $this->json($superClient);
        self::assertSame('/uploads/products/photo.jpg', $detailAfter['image'] ?? null);

        // 7. Super admin can now approve and publish it, and it becomes visible on the storefront.
        $superClient->jsonRequest('POST', '/api/v1/admin/catalog/submissions/products/'.$slug.'/approve');
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        self::assertSame('APPROVED', $this->storedStatus($slug));

        $superClient->jsonRequest('PATCH', '/api/v1/admin/catalog/products/'.$slug.'/publication', ['published' => true]);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));

        $superClient->request('GET', '/api/v1/storefront/products/'.$slug);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
    }

    public function testSuperAdminAddingImageAutoApprovesAndRemovingImageReopensApproval(): void
    {
        $adminClient = $this->clientFor($this->createUser('ROLE_ADMIN'));
        $superClient = $this->clientFor($this->createUser('ROLE_SUPER_ADMIN'));

        $slug = $this->uniqueSlug('img-super');

        $adminClient->jsonRequest('POST', '/api/v1/admin/catalog/products', $this->productPayload($slug, ''));
        self::assertSame(Response::HTTP_CREATED, $this->responseStatus($adminClient));
        $this->productSlugs[] = $slug;
        self::assertSame('PENDING_APPROVAL', $this->storedStatus($slug));

        // Super admin attaches an image -> reviewerSave auto-approves.
        $superClient->jsonRequest('PUT', '/api/v1/admin/catalog/products/'.$slug, $this->productPayload($slug, '/uploads/products/added.jpg'));
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        self::assertSame('APPROVED', $this->storedStatus($slug));

        $superClient->jsonRequest('PATCH', '/api/v1/admin/catalog/products/'.$slug.'/publication', ['published' => true]);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        $superClient->request('GET', '/api/v1/storefront/products/'.$slug);
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));

        // Super admin removes the image -> reopens to PENDING_APPROVAL and disappears from storefront.
        $superClient->jsonRequest('PUT', '/api/v1/admin/catalog/products/'.$slug, $this->productPayload($slug, ''));
        self::assertSame(Response::HTTP_OK, $this->responseStatus($superClient));
        self::assertSame('PENDING_APPROVAL', $this->storedStatus($slug));

        $superClient->request('GET', '/api/v1/storefront/products/'.$slug);
        self::assertSame(Response::HTTP_NOT_FOUND, $this->responseStatus($superClient));
    }

    public function testStorefrontVisibilityHidesApprovedPublishedProductWithBlankImage(): void
    {
        $adminClient = $this->clientFor($this->createUser('ROLE_ADMIN'));
        $slug = $this->uniqueSlug('img-vis');

        $adminClient->jsonRequest('POST', '/api/v1/admin/catalog/products', $this->productPayload($slug, ''));
        self::assertResponseStatusCodeSame(Response::HTTP_CREATED);
        $this->productSlugs[] = $slug;

        $this->db()->executeStatement(
            "UPDATE storefront_product_view SET approval_status = 'APPROVED', published = true WHERE slug = :slug",
            ['slug' => $slug],
        );

        $adminClient->request('GET', '/api/v1/storefront/products/'.$slug);
        self::assertResponseStatusCodeSame(Response::HTTP_NOT_FOUND);
    }

    /** @return array<string, mixed> */
    private function productPayload(string $slug, string $image): array
    {
        return [
            'slug' => $slug,
            'name' => 'Produit '.$slug,
            'brand' => 'Sopal',
            'ref' => 'IMG-001',
            'category' => self::CATEGORY,
            'sub' => '',
            'price' => '200',
            'oldPrice' => null,
            'stock' => 'in',
            'material' => 'Céramique',
            'dims' => '50 cm',
            'image' => $image,
            'isNew' => false,
            'best' => false,
            'headrest' => false,
            'description' => 'Produit de test.',
            'variants' => [],
        ];
    }

    private function storedStatus(string $slug): string
    {
        return (string) $this->db()->fetchOne(
            'SELECT approval_status FROM catalog_submission WHERE slug = :slug',
            ['slug' => $slug],
        );
    }

    private function createUser(string $role): CustomerUser
    {
        $id = Uuid::v7()->toRfc4122();
        $email = sprintf('img.required.%s@example.com', $id);

        $this->db()->insert('customer_profile', [
            'id' => $id,
            'name' => 'Test '.$role,
            'email' => $email,
            'password_hash' => null,
            'role' => $role,
            'status' => 'active',
        ]);
        $this->userIds[] = $id;

        return new CustomerUser($id, $email, null, $role, 'active');
    }

    private function clientFor(CustomerUser $user): KernelBrowser
    {
        self::ensureKernelShutdown();
        $client = self::createClient();
        $client->loginUser($user);

        return $client;
    }

    /** @phpstan-impure */
    private function responseStatus(KernelBrowser $client): int
    {
        return $client->getResponse()->getStatusCode();
    }

    /** @return array<string, mixed> */
    private function json(KernelBrowser $client): array
    {
        $content = $client->getResponse()->getContent();
        self::assertIsString($content);
        $decoded = json_decode($content, true);
        self::assertIsArray($decoded);

        /* @var array<string, mixed> $decoded */
        return $decoded;
    }

    private function uniqueSlug(string $prefix): string
    {
        return $prefix.'-'.bin2hex(random_bytes(6));
    }

    private function db(): Connection
    {
        if (null !== $this->connection) {
            return $this->connection;
        }

        $container = self::getContainer();
        /** @var Connection $connection */
        $connection = $container->get(Connection::class);
        $this->connection = $connection;

        return $connection;
    }
}
