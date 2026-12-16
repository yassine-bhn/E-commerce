<?php

declare(strict_types=1);

namespace DoctrineMigrations;

use Doctrine\DBAL\Schema\Schema;
use Doctrine\Migrations\AbstractMigration;

/**
 * Add nullable `price_ht_minor` to `storefront_product_view` so the back office can persist
 * the HT (hors taxe) input alongside `vat_rate` and the published TTC price (`price_minor`).
 */
final class Version20261216000000 extends AbstractMigration
{
    public function getDescription(): string
    {
        return 'Add nullable price_ht_minor to storefront_product_view';
    }

    public function up(Schema $schema): void
    {
        $this->addSql('ALTER TABLE storefront_product_view ADD COLUMN price_ht_minor INTEGER DEFAULT NULL');
    }

    public function down(Schema $schema): void
    {
        $this->addSql('ALTER TABLE storefront_product_view DROP COLUMN price_ht_minor');
    }
}
