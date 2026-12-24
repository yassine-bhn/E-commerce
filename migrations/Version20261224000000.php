<?php

declare(strict_types=1);

namespace DoctrineMigrations;

use Doctrine\DBAL\Schema\Schema;
use Doctrine\Migrations\AbstractMigration;

/**
 * Add nullable `parent_brand` to `storefront_brand` so sub-brands / brand categories
 * (e.g. CBM -> NOBILIS) can be linked to their mother marque while remaining hidden
 * from public storefront brand labels and filters.
 */
final class Version20261224000000 extends AbstractMigration
{
    public function getDescription(): string
    {
        return 'Add nullable parent_brand to storefront_brand for mother-marque hierarchy';
    }

    public function up(Schema $schema): void
    {
        $this->addSql('ALTER TABLE storefront_brand ADD COLUMN parent_brand VARCHAR(64) DEFAULT NULL');
        $this->addSql(
            'ALTER TABLE storefront_brand ADD CONSTRAINT fk_storefront_brand_parent FOREIGN KEY (parent_brand) REFERENCES storefront_brand (name) ON UPDATE CASCADE ON DELETE SET NULL',
        );
    }

    public function down(Schema $schema): void
    {
        $this->addSql('ALTER TABLE storefront_brand DROP CONSTRAINT fk_storefront_brand_parent');
        $this->addSql('ALTER TABLE storefront_brand DROP COLUMN parent_brand');
    }
}
