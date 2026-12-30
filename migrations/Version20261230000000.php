<?php

declare(strict_types=1);

namespace DoctrineMigrations;

use Doctrine\DBAL\Schema\Schema;
use Doctrine\Migrations\AbstractMigration;

/**
 * Allows `free_delivery_threshold_minor` to be NULL so operators can toggle the free-delivery
 * threshold OFF (home delivery always charges `delivery_fee_minor`).
 */
final class Version20261230000000 extends AbstractMigration
{
    public function getDescription(): string
    {
        return 'Allow null free_delivery_threshold_minor on storefront_shipping_policy';
    }

    public function up(Schema $schema): void
    {
        $this->addSql('ALTER TABLE storefront_shipping_policy ALTER COLUMN free_delivery_threshold_minor DROP NOT NULL');
    }

    public function down(Schema $schema): void
    {
        $this->addSql('UPDATE storefront_shipping_policy SET free_delivery_threshold_minor = 1000000 WHERE free_delivery_threshold_minor IS NULL');
        $this->addSql('ALTER TABLE storefront_shipping_policy ALTER COLUMN free_delivery_threshold_minor SET NOT NULL');
    }
}
