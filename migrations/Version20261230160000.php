<?php

declare(strict_types=1);

namespace DoctrineMigrations;

use Doctrine\DBAL\Schema\Schema;
use Doctrine\Migrations\AbstractMigration;

/**
 * Product reviews stay hidden until an admin approves them. Rows that already exist were public,
 * so they are marked approved in the same migration.
 */
final class Version20261230160000 extends AbstractMigration
{
    public function getDescription(): string
    {
        return 'Add moderation status to storefront product reviews';
    }

    public function up(Schema $schema): void
    {
        $this->addSql("ALTER TABLE storefront_product_review ADD status VARCHAR(16) NOT NULL DEFAULT 'pending'");
        $this->addSql("ALTER TABLE storefront_product_review ADD CONSTRAINT chk_storefront_product_review_status CHECK (status IN ('pending', 'approved', 'rejected'))");
        $this->addSql('ALTER TABLE storefront_product_review ADD author_user_id UUID DEFAULT NULL');
        $this->addSql('ALTER TABLE storefront_product_review ADD reviewed_by UUID DEFAULT NULL');
        $this->addSql('ALTER TABLE storefront_product_review ADD reviewed_at TIMESTAMP(0) WITH TIME ZONE DEFAULT NULL');
        $this->addSql("UPDATE storefront_product_review SET status = 'approved'");
        $this->addSql('CREATE INDEX idx_review_status_created ON storefront_product_review (status, created_at DESC, id DESC)');
    }

    public function down(Schema $schema): void
    {
        $this->addSql('DROP INDEX idx_review_status_created');
        $this->addSql('ALTER TABLE storefront_product_review DROP CONSTRAINT chk_storefront_product_review_status');
        $this->addSql('ALTER TABLE storefront_product_review DROP reviewed_at');
        $this->addSql('ALTER TABLE storefront_product_review DROP reviewed_by');
        $this->addSql('ALTER TABLE storefront_product_review DROP author_user_id');
        $this->addSql('ALTER TABLE storefront_product_review DROP status');
    }
}
