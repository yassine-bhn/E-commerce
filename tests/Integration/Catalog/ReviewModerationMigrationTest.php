<?php

declare(strict_types=1);

namespace App\Tests\Integration\Catalog;

use App\Tests\Integration\Catalog\Support\MigrationProbeDatabase;
use Doctrine\DBAL\Connection;
use Doctrine\Migrations\Configuration\Connection\ExistingConnection;
use Doctrine\Migrations\Configuration\Migration\ConfigurationArray;
use Doctrine\Migrations\DependencyFactory;
use Doctrine\Migrations\MigratorConfiguration;
use Doctrine\Migrations\Version\Direction;
use Doctrine\Migrations\Version\Version;
use Symfony\Bundle\FrameworkBundle\Test\KernelTestCase;

/**
 * Product review moderation migration: adds the moderation columns, marks existing public rows
 * approved (so they stay public), defaults new rows to pending, and rolls back cleanly.
 */
final class ReviewModerationMigrationTest extends KernelTestCase
{
    private const string MIGRATION = 'DoctrineMigrations\Version20261230160000';
    private const string PREVIOUS_MIGRATION = 'DoctrineMigrations\Version20261230000000';
    private const string REVIEW_ID = '0192c000-9000-7000-8000-000000000001';

    private static ?MigrationProbeDatabase $probe = null;

    protected function setUp(): void
    {
        $kernel = self::bootKernel();
        self::$probe = MigrationProbeDatabase::inTestEnvironment(self::connection(), $kernel->getEnvironment());
    }

    public static function tearDownAfterClass(): void
    {
        self::$probe?->drop();
        self::$probe = null;
        parent::tearDownAfterClass();
    }

    public function testExistingReviewsAreApprovedWhileNewRowsDefaultToPending(): void
    {
        $probe = self::probe();
        $probe->create();
        $probe->migrateUpTo(self::PREVIOUS_MIGRATION);

        $probe->connection()->executeStatement(
            'INSERT INTO storefront_product_review (id, product_slug, author_name, rating, comment)
             VALUES (:id, :slug, :author, :rating, :comment)',
            [
                'id' => self::REVIEW_ID,
                'slug' => 'migration-review-product',
                'author' => 'Client historique',
                'rating' => 5,
                'comment' => 'Avis publié avant la modération.',
            ],
        );

        $probe->migrateUpTo(self::MIGRATION);

        $existing = $probe->connection()->fetchAssociative(
            'SELECT status, author_user_id, reviewed_by, reviewed_at
             FROM storefront_product_review WHERE id = :id',
            ['id' => self::REVIEW_ID],
        );
        self::assertIsArray($existing);
        self::assertSame('approved', $existing['status'], 'an existing public review stays public after the migration');
        self::assertNull($existing['author_user_id']);
        self::assertNull($existing['reviewed_by']);
        self::assertNull($existing['reviewed_at']);

        $probe->connection()->executeStatement(
            'INSERT INTO storefront_product_review (id, product_slug, author_name, rating, comment)
             VALUES (:id, :slug, :author, :rating, :comment)',
            [
                'id' => '0192c000-9000-7000-8000-000000000002',
                'slug' => 'migration-review-product',
                'author' => 'Client nouveau',
                'rating' => 4,
                'comment' => 'Avis déposé après la migration.',
            ],
        );
        self::assertSame(
            'pending',
            $probe->connection()->fetchOne(
                'SELECT status FROM storefront_product_review WHERE id = :id',
                ['id' => '0192c000-9000-7000-8000-000000000002'],
            ),
            'a new review starts pending moderation',
        );
    }

    public function testRollingBackDropsOnlyTheModerationColumnsAndKeepsReviewRows(): void
    {
        $probe = self::probe();
        $probe->create();
        $probe->migrateUpTo(self::MIGRATION);

        self::assertSame(
            ['status', 'author_user_id', 'reviewed_by', 'reviewed_at'],
            $probe->existingColumns('storefront_product_review', 'status', 'author_user_id', 'reviewed_by', 'reviewed_at'),
        );

        $probe->connection()->executeStatement(
            'INSERT INTO storefront_product_review (id, product_slug, author_name, rating, comment)
             VALUES (:id, :slug, :author, :rating, :comment)',
            [
                'id' => self::REVIEW_ID,
                'slug' => 'migration-review-product',
                'author' => 'Client historique',
                'rating' => 5,
                'comment' => 'Avis avant rollback.',
            ],
        );

        self::rollBackReviewModerationMigration($probe);

        self::assertSame(
            [],
            $probe->existingColumns('storefront_product_review', 'status', 'author_user_id', 'reviewed_by', 'reviewed_at'),
        );
        self::assertSame(
            'Client historique',
            $probe->connection()->fetchOne(
                'SELECT author_name FROM storefront_product_review WHERE id = :id',
                ['id' => self::REVIEW_ID],
            ),
        );
    }

    private static function rollBackReviewModerationMigration(MigrationProbeDatabase $probe): void
    {
        $dependencyFactory = DependencyFactory::fromConnection(
            new ConfigurationArray(['migrations_paths' => ['DoctrineMigrations' => dirname(__DIR__, 3).'/migrations']]),
            new ExistingConnection($probe->connection()),
        );
        $dependencyFactory->getMetadataStorage()->ensureInitialized();
        $version = new Version(self::MIGRATION);
        $executed = $dependencyFactory->getMetadataStorage()->getExecutedMigrations();
        if (!$executed->hasMigration($version)) {
            self::fail(sprintf('The probe database never ran %s.', (string) $version));
        }
        if (!$executed->getLast()->getVersion()->equals($version)) {
            self::fail(sprintf('%s is not the last executed migration.', (string) $version));
        }
        $plan = $dependencyFactory->getMigrationPlanCalculator()->getPlanForVersions([$version], Direction::DOWN);
        $dependencyFactory->getMigrator()->migrate($plan, new MigratorConfiguration());
    }

    private static function probe(): MigrationProbeDatabase
    {
        assert(self::$probe instanceof MigrationProbeDatabase);

        return self::$probe;
    }

    private static function connection(): Connection
    {
        $connection = static::getContainer()->get(Connection::class);
        assert($connection instanceof Connection);

        return $connection;
    }
}
