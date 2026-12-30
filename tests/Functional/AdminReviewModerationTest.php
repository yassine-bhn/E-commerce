<?php

declare(strict_types=1);

namespace App\Tests\Functional;

use App\Identity\Infrastructure\Security\CustomerUser;
use Doctrine\DBAL\Connection;
use Doctrine\DBAL\ParameterType;
use Symfony\Bundle\FrameworkBundle\KernelBrowser;
use Symfony\Bundle\FrameworkBundle\Test\WebTestCase;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Uid\Uuid;

/**
 * Product review moderation: pending reviews stay private, admin decisions publish or hide them
 * and refresh the product view's rating and count, and the author is resolved from the account.
 */
final class AdminReviewModerationTest extends WebTestCase
{
    private KernelBrowser $client;

    private ?Connection $connection = null;

    private string $categorySlug;

    private string $productSlug;

    /** @var list<string> */
    private array $reviewIds = [];

    /** @var list<string> */
    private array $userIds = [];

    protected function setUp(): void
    {
        $this->client = static::createClient();
        $pool = static::getContainer()->get('cache.rate_limiter');
        if ($pool instanceof \Psr\Cache\CacheItemPoolInterface) {
            $pool->clear();
        }
        $token = bin2hex(random_bytes(4));
        $this->categorySlug = 'review-category-'.$token;
        $this->productSlug = 'review-product-'.$token;

        $this->db()->insert('storefront_category', [
            'slug' => $this->categorySlug,
            'label' => 'Review category '.$token,
            'subcategories' => '[]',
            'quote_eligible' => false,
            'sort_order' => 999,
            'parent_slug' => null,
            'hidden' => false,
            'approval_status' => 'APPROVED',
        ], [
            'quote_eligible' => ParameterType::BOOLEAN,
            'sort_order' => ParameterType::INTEGER,
            'hidden' => ParameterType::BOOLEAN,
        ]);

        $this->seedProduct($this->productSlug, $this->categorySlug, 'Produit à avis '.$token);
    }

    protected function tearDown(): void
    {
        if ([] !== $this->reviewIds) {
            $this->db()->executeStatement(
                'DELETE FROM storefront_product_review WHERE id IN (:ids)',
                ['ids' => $this->reviewIds],
                ['ids' => \Doctrine\DBAL\ArrayParameterType::STRING],
            );
        }
        $this->db()->executeStatement(
            'DELETE FROM storefront_product_review WHERE product_slug = :slug',
            ['slug' => $this->productSlug],
        );
        $this->db()->executeStatement(
            'DELETE FROM storefront_product_view WHERE slug = :slug',
            ['slug' => $this->productSlug],
        );
        $this->db()->executeStatement(
            'DELETE FROM storefront_category WHERE slug = :slug',
            ['slug' => $this->categorySlug],
        );
        foreach ($this->userIds as $id) {
            $this->db()->executeStatement('DELETE FROM customer_profile WHERE id = :id', ['id' => $id]);
        }
        $this->reviewIds = [];
        $this->userIds = [];

        parent::tearDown();
    }

    public function testAPendingReviewIsAbsentFromThePublicListAverageAndCount(): void
    {
        $this->seedReview($this->productSlug, 'Public', 4, 'approved');
        $pendingId = $this->seedReview($this->productSlug, 'En attente', 5, 'pending');

        $this->client->request('GET', '/api/v1/storefront/products/'.$this->productSlug.'/reviews');
        self::assertResponseIsSuccessful();
        $data = $this->json();

        self::assertSame(1, $data['count']);
        self::assertSame(4.0, $data['averageRating']);
        self::assertCount(1, $data['items']);
        self::assertNotSame($pendingId, $data['items'][0]['id']);
    }

    public function testApprovalMakesTheReviewPublicAndRefreshesTheProductRatingAndCount(): void
    {
        $approvedId = $this->seedReview($this->productSlug, 'Publié', 4, 'approved', null, new \DateTimeImmutable('-2 minutes'));
        $pendingId = $this->seedReview($this->productSlug, 'En attente', 5, 'pending', null, new \DateTimeImmutable('-1 minute'));

        $this->client->loginUser($this->createUser('ROLE_ADMIN'));
        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$pendingId.'/approve');
        self::assertResponseIsSuccessful();
        self::assertSame(['id' => $pendingId, 'status' => 'approved'], $this->json());

        $this->client->request('GET', '/api/v1/storefront/products/'.$this->productSlug.'/reviews');
        self::assertResponseIsSuccessful();
        $data = $this->json();
        self::assertSame(2, $data['count']);
        self::assertSame(4.5, $data['averageRating']);
        self::assertSame([$pendingId, $approvedId], array_column($data['items'], 'id'));

        $row = $this->db()->fetchAssociative(
            'SELECT p.rating, p.reviews, r.status, r.reviewed_by, r.reviewed_at FROM storefront_product_view p
             JOIN storefront_product_review r ON r.product_slug = p.slug
             WHERE p.slug = :slug AND r.id = :id',
            ['slug' => $this->productSlug, 'id' => $pendingId],
        );
        self::assertIsArray($row);
        self::assertSame(4.5, (float) $row['rating']);
        self::assertSame(2, (int) $row['reviews']);
        self::assertNotNull($row['reviewed_by']);
        self::assertNotNull($row['reviewed_at']);
    }

    public function testRejectingAnApprovedReviewHidesItAndRefreshesTheProductColumns(): void
    {
        $keptId = $this->seedReview($this->productSlug, 'Gardé', 3, 'approved');
        $rejectedId = $this->seedReview($this->productSlug, 'Retiré', 5, 'approved');

        $this->client->loginUser($this->createUser('ROLE_ADMIN'));
        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$rejectedId.'/reject');
        self::assertResponseIsSuccessful();
        self::assertSame(['id' => $rejectedId, 'status' => 'rejected'], $this->json());

        $this->client->request('GET', '/api/v1/storefront/products/'.$this->productSlug.'/reviews');
        self::assertResponseIsSuccessful();
        $data = $this->json();
        self::assertSame(1, $data['count']);
        self::assertSame(3.0, $data['averageRating']);
        self::assertSame([$keptId], array_column($data['items'], 'id'));

        $row = $this->db()->fetchAssociative(
            'SELECT rating, reviews FROM storefront_product_view WHERE slug = :slug',
            ['slug' => $this->productSlug],
        );
        self::assertIsArray($row);
        self::assertSame(3.0, (float) $row['rating']);
        self::assertSame(1, (int) $row['reviews']);
    }

    public function testChangingADecisionBackUpdatesThePublicStateAgain(): void
    {
        $reviewId = $this->seedReview($this->productSlug, 'Retour', 5, 'rejected');
        $admin = $this->createUser('ROLE_ADMIN');
        $this->client->loginUser($admin);

        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$reviewId.'/approve');
        self::assertResponseIsSuccessful();

        $this->client->request('GET', '/api/v1/storefront/products/'.$this->productSlug.'/reviews');
        self::assertResponseIsSuccessful();
        self::assertSame(1, $this->json()['count']);

        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$reviewId.'/reject');
        self::assertResponseIsSuccessful();

        $this->client->request('GET', '/api/v1/storefront/products/'.$this->productSlug.'/reviews');
        self::assertResponseIsSuccessful();
        $data = $this->json();
        self::assertSame(0, $data['count']);
        self::assertSame(0.0, $data['averageRating']);
        self::assertSame(0, (int) $this->db()->fetchOne(
            'SELECT reviews FROM storefront_product_view WHERE slug = :slug',
            ['slug' => $this->productSlug],
        ));
    }

    public function testRepeatingTheCurrentDecisionIsANoOpThatAnswers200(): void
    {
        $reviewId = $this->seedReview($this->productSlug, 'Déjà', 4, 'pending');
        $admin = $this->createUser('ROLE_ADMIN');
        $this->client->loginUser($admin);

        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$reviewId.'/approve');
        self::assertResponseIsSuccessful();
        $before = $this->db()->fetchAssociative(
            'SELECT reviewed_by, reviewed_at FROM storefront_product_review WHERE id = :id',
            ['id' => $reviewId],
        );
        self::assertIsArray($before);

        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$reviewId.'/approve');
        self::assertResponseIsSuccessful();
        self::assertSame(['id' => $reviewId, 'status' => 'approved'], $this->json());

        $after = $this->db()->fetchAssociative(
            'SELECT reviewed_by, reviewed_at FROM storefront_product_review WHERE id = :id',
            ['id' => $reviewId],
        );
        self::assertIsArray($after);
        self::assertSame($before['reviewed_by'], $after['reviewed_by']);
        self::assertSame($before['reviewed_at'], $after['reviewed_at']);
    }

    public function testAGuestSubmissionStoresTheTypedNameAndPendingStatus(): void
    {
        $this->client->jsonRequest('POST', '/api/v1/storefront/products/'.$this->productSlug.'/reviews', [
            'author' => 'Visiteur Invité',
            'rating' => 5,
            'comment' => 'Très bon produit.',
        ]);
        self::assertResponseStatusCodeSame(Response::HTTP_CREATED);
        $created = $this->json();
        self::assertSame('pending', $created['status']);
        self::assertIsString($created['id']);

        $row = $this->db()->fetchAssociative(
            'SELECT author_name, author_user_id, status, rating, comment FROM storefront_product_review WHERE id = :id',
            ['id' => $created['id']],
        );
        self::assertIsArray($row);
        self::assertSame('Visiteur Invité', $row['author_name']);
        self::assertNull($row['author_user_id']);
        self::assertSame('pending', $row['status']);

        $this->client->request('GET', '/api/v1/storefront/products/'.$this->productSlug.'/reviews');
        self::assertResponseIsSuccessful();
        self::assertSame(0, $this->json()['count']);
    }

    public function testASignedInSubmissionStoresTheProfileNameAndIgnoresTheBodyAuthor(): void
    {
        $customer = $this->createUser('ROLE_USER', 'Compte Client');
        $this->client->loginUser($customer);

        $this->client->jsonRequest('POST', '/api/v1/storefront/products/'.$this->productSlug.'/reviews', [
            'author' => 'Un Autre Nom',
            'rating' => 4,
            'comment' => 'Avis depuis mon compte.',
        ]);
        self::assertResponseStatusCodeSame(Response::HTTP_CREATED);
        $created = $this->json();
        self::assertSame('pending', $created['status']);

        $row = $this->db()->fetchAssociative(
            'SELECT author_name, author_user_id FROM storefront_product_review WHERE id = :id',
            ['id' => $created['id']],
        );
        self::assertIsArray($row);
        self::assertSame('Compte Client', $row['author_name']);
        self::assertSame($customer->getId(), $row['author_user_id']);
    }

    public function testASignedInSubmissionFallsBackToTheAccountEmailWhenTheProfileNameIsEmpty(): void
    {
        $customer = $this->createUser('ROLE_USER', '');
        $this->client->loginUser($customer);

        $this->client->jsonRequest('POST', '/api/v1/storefront/products/'.$this->productSlug.'/reviews', [
            'author' => 'Ignored',
            'rating' => 4,
            'comment' => 'Avis sans nom.',
        ]);
        self::assertResponseStatusCodeSame(Response::HTTP_CREATED);
        $created = $this->json();

        $row = $this->db()->fetchAssociative(
            'SELECT author_name, author_user_id FROM storefront_product_review WHERE id = :id',
            ['id' => $created['id']],
        );
        self::assertIsArray($row);
        self::assertSame($customer->getEmail(), $row['author_name']);
        self::assertSame($customer->getId(), $row['author_user_id']);
    }

    public function testSubmissionValidationRejectsMissingGuestNameEmptyCommentAndOutOfRangeRating(): void
    {
        $cases = [
            'missing guest name' => ['author' => '  ', 'rating' => 5, 'comment' => 'Texte'],
            'empty comment' => ['author' => 'Visiteur', 'rating' => 5, 'comment' => ' '],
            'rating below one' => ['author' => 'Visiteur', 'rating' => 0, 'comment' => 'Texte'],
            'rating above five' => ['author' => 'Visiteur', 'rating' => 6, 'comment' => 'Texte'],
            'missing rating' => ['author' => 'Visiteur', 'comment' => 'Texte'],
        ];

        foreach ($cases as $label => $payload) {
            $this->client->jsonRequest('POST', '/api/v1/storefront/products/'.$this->productSlug.'/reviews', $payload);
            self::assertResponseStatusCodeSame(Response::HTTP_BAD_REQUEST, $label);
        }
    }

    public function testAdminReviewListFiltersByStatusAndPaginatesWithACursor(): void
    {
        $pendingOne = $this->seedReview($this->productSlug, 'Un', 5, 'pending', null, new \DateTimeImmutable('-3 minutes'));
        $pendingTwo = $this->seedReview($this->productSlug, 'Deux', 4, 'pending', null, new \DateTimeImmutable('-2 minutes'));
        $approved = $this->seedReview($this->productSlug, 'Trois', 3, 'approved', null, new \DateTimeImmutable('-1 minute'));

        $this->client->loginUser($this->createUser('ROLE_ADMIN'));

        $this->client->request('GET', '/api/v1/admin/reviews?status=pending&limit=1');
        self::assertResponseIsSuccessful();
        $first = $this->json();
        self::assertCount(1, $first['items']);
        self::assertSame($pendingTwo, $first['items'][0]['id']);
        self::assertSame($this->productSlug, $first['items'][0]['productSlug']);
        self::assertSame($this->categorySlug, $first['items'][0]['productCategorySlug']);
        self::assertSame('Sanitaires', $first['items'][0]['productSubcategory']);
        self::assertSame(
            ['/uploads/products/review.jpg', '/uploads/products/review-2.jpg'],
            $first['items'][0]['productImages'],
        );
        self::assertSame('Deux', $first['items'][0]['author']);
        self::assertSame('guest', $first['items'][0]['authorType']);
        self::assertSame(4, $first['items'][0]['rating']);
        self::assertSame('pending', $first['items'][0]['status']);
        self::assertMatchesRegularExpression(
            '/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/',
            $first['items'][0]['date'],
        );
        self::assertTrue($first['meta']['hasMore']);
        self::assertIsString($first['meta']['nextCursor']);

        $this->client->request('GET', '/api/v1/admin/reviews?status=pending&limit=1&cursor='.rawurlencode($first['meta']['nextCursor']));
        self::assertResponseIsSuccessful();
        $second = $this->json();
        self::assertCount(1, $second['items']);
        self::assertSame($pendingOne, $second['items'][0]['id']);
        self::assertFalse($second['meta']['hasMore']);

        $this->client->request('GET', '/api/v1/admin/reviews?status=approved');
        self::assertResponseIsSuccessful();
        $approvedItems = $this->json()['items'];
        self::assertContains($approved, array_column($approvedItems, 'id'));
        self::assertSame(['approved'], array_values(array_unique(array_column($approvedItems, 'status'))));
    }

    public function testOnlyAdminsMayReadModerateAndModeratingAnUnknownReviewAnswers404(): void
    {
        $reviewId = $this->seedReview($this->productSlug, 'Avis', 4, 'pending');

        $this->client->request('GET', '/api/v1/admin/reviews');
        self::assertResponseStatusCodeSame(Response::HTTP_UNAUTHORIZED);

        $this->client->loginUser($this->createUser('ROLE_USER'));
        $this->client->request('GET', '/api/v1/admin/reviews');
        self::assertResponseStatusCodeSame(Response::HTTP_FORBIDDEN);
        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.$reviewId.'/approve');
        self::assertResponseStatusCodeSame(Response::HTTP_FORBIDDEN);

        $this->client->loginUser($this->createUser('ROLE_SUPER_ADMIN'));
        $this->client->request('GET', '/api/v1/admin/reviews');
        self::assertResponseIsSuccessful();
        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/'.Uuid::v7()->toRfc4122().'/approve');
        self::assertResponseStatusCodeSame(Response::HTTP_NOT_FOUND);
        $this->client->jsonRequest('POST', '/api/v1/admin/reviews/not-a-uuid/reject');
        self::assertResponseStatusCodeSame(Response::HTTP_NOT_FOUND);
        $this->client->request('GET', '/api/v1/admin/reviews?cursor=not-base64');
        self::assertResponseStatusCodeSame(Response::HTTP_BAD_REQUEST);
    }

    public function testTheAdminListShowsWhetherTheAuthorIsAGuestOrAnAccount(): void
    {
        $customer = $this->createUser('ROLE_USER', 'Client Compte');
        $guestId = $this->seedReview($this->productSlug, 'Invité', 5, 'pending', null, new \DateTimeImmutable('-2 minutes'));
        $accountId = $this->seedReview($this->productSlug, 'Client Compte', 4, 'pending', $customer->getId(), new \DateTimeImmutable('-1 minute'));

        $this->client->loginUser($this->createUser('ROLE_ADMIN'));
        $this->client->request('GET', '/api/v1/admin/reviews?status=pending');
        self::assertResponseIsSuccessful();
        $items = $this->json()['items'];

        self::assertSame([$accountId, $guestId], array_column($items, 'id'));
        self::assertSame('account', $items[0]['authorType']);
        self::assertSame('guest', $items[1]['authorType']);
    }

    public function testSubmittingToAHiddenProductIsNotFound(): void
    {
        $this->db()->executeStatement(
            "UPDATE storefront_product_view SET approval_status = 'PENDING_APPROVAL' WHERE slug = :slug",
            ['slug' => $this->productSlug],
        );

        $this->client->jsonRequest('POST', '/api/v1/storefront/products/'.$this->productSlug.'/reviews', [
            'author' => 'Visiteur',
            'rating' => 5,
            'comment' => 'Texte',
        ]);
        self::assertResponseStatusCodeSame(Response::HTTP_NOT_FOUND);
    }

    private function seedProduct(string $slug, string $categorySlug, string $name): void
    {
        $this->db()->insert('storefront_product_view', [
            'id' => Uuid::v7()->toRfc4122(),
            'slug' => $slug,
            'name' => $name,
            'brand' => 'Sopal',
            'ref' => strtoupper(substr(hash('sha256', $slug), 0, 8)),
            'category_slug' => $categorySlug,
            'subcategory' => 'Sanitaires',
            'price_minor' => 12_000,
            'old_price_minor' => null,
            'currency' => 'TND',
            'stock' => 'in',
            'material' => 'Acier',
            'dims' => '10 x 20 cm',
            'image_path' => '/uploads/products/review.jpg',
            'additional_images' => json_encode(['/uploads/products/review-2.jpg'], JSON_THROW_ON_ERROR),
            'rating' => 0.0,
            'reviews' => 0,
            'is_new' => false,
            'is_best' => false,
            'headrest' => false,
            'description' => 'Produit de test des avis.',
            'variants' => '[]',
            'approval_status' => 'APPROVED',
            'published' => true,
        ], [
            'price_minor' => ParameterType::INTEGER,
            'rating' => ParameterType::STRING,
            'reviews' => ParameterType::INTEGER,
            'is_new' => ParameterType::BOOLEAN,
            'is_best' => ParameterType::BOOLEAN,
            'headrest' => ParameterType::BOOLEAN,
            'published' => ParameterType::BOOLEAN,
        ]);
    }

    private function seedReview(
        string $productSlug,
        string $author,
        int $rating,
        string $status,
        ?string $authorUserId = null,
        ?\DateTimeImmutable $createdAt = null,
    ): string {
        $id = Uuid::v7()->toRfc4122();
        $this->reviewIds[] = $id;
        $row = [
            'id' => $id,
            'product_slug' => $productSlug,
            'author_name' => $author,
            'author_user_id' => $authorUserId,
            'rating' => $rating,
            'comment' => 'Avis de '.$author,
            'status' => $status,
        ];
        if (null !== $createdAt) {
            $row['created_at'] = $createdAt->format('Y-m-d H:i:sP');
        }

        $this->db()->insert(
            'storefront_product_review',
            $row,
            ['rating' => ParameterType::INTEGER],
        );

        return $id;
    }

    private function createUser(string $role, string $name = 'Review Admin'): CustomerUser
    {
        $id = Uuid::v7()->toRfc4122();
        $email = sprintf('review.%s@example.com', $id);
        $this->db()->insert('customer_profile', [
            'id' => $id,
            'name' => $name,
            'email' => $email,
            'role' => $role,
            'status' => 'active',
        ]);
        $this->userIds[] = $id;

        return new CustomerUser($id, $email, null, $role, 'active');
    }

    private function db(): Connection
    {
        if (null === $this->connection) {
            $connection = static::getContainer()->get(Connection::class);
            \assert($connection instanceof Connection);
            $this->connection = $connection;
        }

        return $this->connection;
    }

    /** @return array<string, mixed> */
    private function json(): array
    {
        /** @var array<string, mixed> $payload */
        $payload = json_decode((string) $this->client->getResponse()->getContent(), true, 512, JSON_THROW_ON_ERROR);

        return $payload;
    }
}
