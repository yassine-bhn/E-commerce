<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Console;

use App\Catalog\Application\Port\CatalogSubmissionCreator;
use App\Catalog\Application\Port\CatalogSubmissionDeleter;
use App\Catalog\Application\Port\CatalogSubmissionReviewer;
use App\Catalog\Domain\Model\CatalogSubmissionKind;
use App\Catalog\Infrastructure\Search\StorefrontProductSearchIndexer;
use Doctrine\DBAL\Connection;
use Symfony\Component\Console\Attribute\AsCommand;
use Symfony\Component\Console\Command\Command;
use Symfony\Component\Console\Input\InputInterface;
use Symfony\Component\Console\Input\InputOption;
use Symfony\Component\Console\Output\OutputInterface;

/**
 * Reclassifies each product's `brand` by product name/reference/brand rules, removing
 * supplier names (SLC, ABID MED, STE EQUIBAT, etc.) and sub-brand categories (CBM -> NOBILIS),
 * and setting unbranded generic products to '' (No marque). Dry-run by default.
 */
#[AsCommand(
    name: 'app:catalog:reclassify-brands',
    description: 'Reclassify product brands to mother marques or No marque (dry-run by default)',
)]
final class ReclassifyProductBrandsCommand extends Command
{
    private const string SOPAL_SERIES = '/\b(SALAKTA|ZEMBRA|ZARZIS|MONASTIR|TOZEUR|TABARKA|SOUSSE|BIZERTE|YASMINE|ZAGHOUAN|EL\s*JEM|DOUZ|KURIAT|SEJNENE|DJERBA|CARTHAGE|KERKENNAH)\b/i';

    /** @var array<string, string> */
    private const array EXTRA_BRANDS = [
        'GEBERIT' => '/\b(GEBERIT|COMBIFIX|DUOFIX)\b/i',
        'AMECAP' => '/\b(AMECAP|AMEC|AME)\b/i',
        'EJIM' => '/\bEJIM\b/i',
        'PIMTAS' => '/\bPIMTAS\b/i',
        'LUXOR' => '/\b(LUXOR|LUX)\b/i',
        'PLACOPLAST' => '/\b(PLACOPLAST|PLCO)\b/i',
        'BOSCH' => '/\bBOSCH\b/i',
        'TEKA' => '/\bTEKA\b/i',
        'SCIPP' => '/\bSCIPP\b/i',
        'ACEM' => '/\bACEM\b/i',
        'SAF' => '/\bSAF\b/i',
        'DURAVIT' => '/\bDURAVIT\b/i',
        'SIBEC' => '/\bSIBEC\b/i',
        'HAD' => '/\bHAD\b/i',
        'HAYWARD' => '/\b(HAYWARD|HYWARD)\b/i',
        'PROPLAST' => '/\bPROPLAST\b/i',
        'KWARTZ' => '/\bKWARTZ\b/i',
        'KRIPSOL' => '/\bKRIPSOL\b/i',
        'KRAVEL' => '/\bKRAVEL\b/i',
        'FORNARA' => '/\bFORNARA\b/i',
        'DAB' => '/\bDAB\b/i',
        'IPA' => '/\bIPA\b/i',
        'PIKESPOOL' => '/\b(PIKESPOOL|PIKES)\b/i',
        'SOMEF' => '/\bSOMEF\b/i',
        'K2S' => '/\bK2S\b/i',
        'AURATON' => '/\bAURATON\b/i',
        'ATLASPOOL' => '/\b(ATLASPOOL|ATLAS\s*POOL)\b/i',
        'HENKEL / TANGIT' => '/\b(HENKEL|TANGIT)\b/i',
        'TOTAL' => '/\bTOTAL\b/i',
        'SIKA' => '/\bSIKA\b/i',
        'INGCO' => '/\bINGCO\b/i',
        'IDEVIT' => '/\bIDEVIT\b/i',
        'VALSIR' => '/\bVALSIR\b/i',
        'ATLANTIC' => '/\bATLANTIC\b/i',
        'ARMATURA' => '/\bARMATURA\b/i',
        'NOOR' => '/\bNOOR\b/i',
        'OSRAM' => '/\bOSRAM\b/i',
        'IMAS' => '/\bIMAS\b/i',
        'ONIX' => '/\bONIX\b/i',
        'LEGRAND' => '/\bLEGRAND\b/i',
        'SCHNEIDER' => '/\bSCHNEIDER\b/i',
        'BAYMAK' => '/\bBAYMAK\b/i',
        'DURAMP' => '/\bDURAMP\b/i',
        'WILO' => '/\bWILO\b/i',
        'KARA' => '/\bKARA\b/i',
    ];

    public function __construct(
        private readonly Connection $connection,
        private readonly CatalogSubmissionCreator $submissions,
        private readonly CatalogSubmissionReviewer $reviews,
        private readonly CatalogSubmissionDeleter $submissionDeletions,
        private readonly StorefrontProductSearchIndexer $indexer,
    ) {
        parent::__construct();
    }

    protected function configure(): void
    {
        $this->addOption(
            'apply',
            null,
            InputOption::VALUE_NONE,
            'Persist brand updates, register missing marques, and prune empty supplier brands',
        );
    }

    protected function execute(InputInterface $input, OutputInterface $output): int
    {
        $apply = true === $input->getOption('apply');

        /** @var list<array{slug: string, name: string, brand: string}> $rows */
        $rows = $this->connection->fetchAllAssociative('SELECT slug, name, brand FROM storefront_product_view');

        $changes = [];
        $summary = [];
        foreach ($rows as $row) {
            $target = self::classify($row['name'], $row['brand']);
            $label = '' === $target ? '(No marque)' : $target;
            $summary[$label] = ($summary[$label] ?? 0) + 1;

            if ($target !== $row['brand']) {
                $changes[$row['slug']] = $target;
            }
        }

        arsort($summary);
        foreach ($summary as $label => $count) {
            $output->writeln(sprintf('  %-20s %d', $label, $count));
        }
        $output->writeln(sprintf('<info>Total products: %d, changes needed: %d</info>', count($rows), count($changes)));

        if (!$apply) {
            $output->writeln('<comment>Dry run: nothing written. Re-run with --apply to apply changes.</comment>');

            return Command::SUCCESS;
        }

        $this->connection->transactional(function () use ($changes): void {
            foreach ($changes as $slug => $target) {
                $this->connection->executeStatement(
                    'UPDATE storefront_product_view SET brand = :brand WHERE slug = :slug',
                    ['brand' => $target, 'slug' => $slug],
                );
            }

            /** @var list<string> $missing */
            $missing = $this->connection->fetchFirstColumn(
                "SELECT DISTINCT p.brand
                   FROM storefront_product_view p
                  WHERE p.brand <> ''
                    AND NOT EXISTS (SELECT 1 FROM storefront_brand b WHERE lower(b.name) = lower(p.brand))",
            );

            foreach ($missing as $brand) {
                $this->connection->executeStatement(
                    'INSERT INTO storefront_brand (name) VALUES (:name) ON CONFLICT (name) DO NOTHING',
                    ['name' => $brand],
                );
                $this->submissions->create(CatalogSubmissionKind::Brand, $brand, 'system:reclassify-brands');
                $this->reviews->reviewerSave(CatalogSubmissionKind::Brand, $brand, 'system:reclassify-brands');
            }

            // Remove empty supplier-only brand rows that no longer carry any product.
            $orphans = $this->connection->fetchFirstColumn(
                'SELECT b.name
                   FROM storefront_brand b
                  WHERE NOT EXISTS (SELECT 1 FROM storefront_product_view p WHERE p.brand = b.name)
                    AND NOT EXISTS (SELECT 1 FROM storefront_brand c WHERE c.parent_brand = b.name)',
            );
            foreach ($orphans as $orphan) {
                $this->connection->executeStatement('DELETE FROM storefront_brand WHERE name = :name', ['name' => $orphan]);
                $this->submissionDeletions->delete(CatalogSubmissionKind::Brand, $orphan);
            }
        });

        try {
            $this->indexer->rebuildAll();
        } catch (\Throwable) {
            $output->writeln('<comment>Warning: Meilisearch reindex skipped (search service unreachable).</comment>');
        }

        $output->writeln(sprintf('<info>Applied %d product brand update(s).</info>', count($changes)));

        return Command::SUCCESS;
    }

    public static function classify(string $name, string $currentBrand): string
    {
        $n = strtoupper($name);
        $b = strtoupper(trim($currentBrand));

        if (str_contains($n, 'NOBILI') || str_contains($b, 'NOBILI') || str_contains($b, 'CBM') || 1 === preg_match('/\bSASSI\b/', $n)) {
            return 'NOBILIS';
        }
        if (str_contains($n, 'SANINDUSA') || str_contains($n, 'SANIDUZA') || str_contains($b, 'SANINDUSA')) {
            return 'SANINDUSA';
        }
        if (1 === preg_match('/\b(SOPAL|SOP|SOPA)\b/', $n) || 'SOPAL' === $b || 1 === preg_match(self::SOPAL_SERIES, $n)) {
            return 'SOPAL';
        }
        if (str_contains($n, 'ASTRAL') || str_contains($n, '(AS)') || 1 === preg_match('/\bASTER\b/', $n) || str_contains($n, 'VICTORIA SILENT') || str_contains($n, 'VICTORIA PLUS')) {
            return 'ASTRAL POOL';
        }
        if (1 === preg_match('/\b(LEO|LEA\s*PUMP|EKJ|XKF|XKJ|LKS)\b/', $n) || 'LEO' === $b) {
            return 'LEA PUMP';
        }
        if (str_contains($n, 'EMAUX')) {
            return 'EMAUX';
        }
        if (str_contains($n, 'FONDITAL')) {
            return 'FONDITAL';
        }
        if (1 === preg_match('/\bBAXI\b/', $n)) {
            return 'BAXI';
        }

        $combined = $n.' '.$b;
        foreach (self::EXTRA_BRANDS as $brand => $pattern) {
            if (1 === preg_match($pattern, $combined)) {
                return $brand;
            }
        }

        return '';
    }
}
