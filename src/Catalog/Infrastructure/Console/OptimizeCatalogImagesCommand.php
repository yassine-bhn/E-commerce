<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Console;

use Doctrine\DBAL\Connection;
use Symfony\Component\Console\Attribute\AsCommand;
use Symfony\Component\Console\Command\Command;
use Symfony\Component\Console\Input\InputInterface;
use Symfony\Component\Console\Input\InputOption;
use Symfony\Component\Console\Output\OutputInterface;
use Symfony\Component\DependencyInjection\Attribute\Autowire;

/**
 * Batch-converts existing oversized PNG/JPEG files in `public/uploads/` to resized WebP siblings
 * and updates the storefront read-model references that point at them.
 *
 * Dry-run by default: pass `--apply` to write WebP files and update database references.
 * Original files are preserved on disk so cached HTML or in-flight requests never 404.
 */
#[AsCommand(
    name: 'app:catalog:optimize-images',
    description: 'Resize and convert existing oversized uploaded images to WebP (dry-run by default)',
)]
final class OptimizeCatalogImagesCommand extends Command
{
    /** @var array<string, int> */
    private const array MAX_DIMENSIONS = [
        'banner' => 1600,
        'products' => 1200,
        'catalogue' => 1200,
        'categories' => 800,
        'brands' => 512,
    ];

    /** Only optimize images saved at least this much smaller as WebP (10%). */
    private const float MIN_SAVINGS_RATIO = 0.10;

    public function __construct(
        private readonly Connection $connection,
        #[Autowire('%kernel.project_dir%')]
        private readonly string $projectDir,
    ) {
        parent::__construct();
    }

    protected function configure(): void
    {
        $this
            ->addOption('apply', null, InputOption::VALUE_NONE, 'Write WebP files and update database references')
            ->addOption('min-kb', null, InputOption::VALUE_REQUIRED, 'Only process files at least this many KB', '80')
            ->addOption('quality', null, InputOption::VALUE_REQUIRED, 'WebP quality (1-100)', '82')
            ->addOption('limit', null, InputOption::VALUE_REQUIRED, 'Max number of files to convert (0 = unlimited)', '0');
    }

    protected function execute(InputInterface $input, OutputInterface $output): int
    {
        if (!function_exists('imagecreatefromstring') || !function_exists('imagewebp')) {
            $output->writeln('<error>PHP GD with WebP support is required to run this command.</error>');

            return Command::FAILURE;
        }

        $apply = true === $input->getOption('apply');
        $minOption = $input->getOption('min-kb');
        $qualityOption = $input->getOption('quality');
        $limitOption = $input->getOption('limit');

        $minBytes = max(1, (int) (is_scalar($minOption) ? $minOption : 80)) * 1024;
        $quality = max(1, min(100, (int) (is_scalar($qualityOption) ? $qualityOption : 82)));
        $limit = max(0, (int) (is_scalar($limitOption) ? $limitOption : 0));

        $uploadsRoot = $this->projectDir.'/public/uploads';
        $paths = $this->referencedPaths();
        $replacements = [];
        $scanned = 0;
        $skipped = 0;
        $converted = 0;
        $bytesBefore = 0;
        $bytesAfter = 0;

        foreach ($paths as $publicPath) {
            if ($limit > 0 && $converted >= $limit) {
                break;
            }

            if (!$this->isConvertiblePath($publicPath)) {
                ++$skipped;
                continue;
            }

            $relative = substr($publicPath, strlen('/uploads/'));
            $folder = explode('/', $relative, 2)[0];
            $maxDim = self::MAX_DIMENSIONS[$folder] ?? null;
            if (null === $maxDim) {
                ++$skipped;
                continue;
            }

            $fullPath = $uploadsRoot.'/'.$relative;
            if (!is_file($fullPath)) {
                ++$skipped;
                continue;
            }

            $originalSize = filesize($fullPath);
            if (false === $originalSize || $originalSize < $minBytes) {
                ++$skipped;
                continue;
            }

            ++$scanned;
            $raw = file_get_contents($fullPath);
            if (false === $raw) {
                ++$skipped;
                continue;
            }

            $webp = $this->toWebp($raw, $maxDim, $quality);
            unset($raw);
            if (null === $webp) {
                ++$skipped;
                continue;
            }

            $newSize = strlen($webp);
            if ($newSize >= $originalSize * (1.0 - self::MIN_SAVINGS_RATIO)) {
                unset($webp);
                ++$skipped;
                continue;
            }

            $newPublicPath = preg_replace('/\.(jpe?g|png)$/i', '.webp', $publicPath);
            if (!is_string($newPublicPath) || $newPublicPath === $publicPath) {
                unset($webp);
                ++$skipped;
                continue;
            }

            $newFullPath = $uploadsRoot.'/'.substr($newPublicPath, strlen('/uploads/'));

            if ($apply) {
                if (false === file_put_contents($newFullPath, $webp)) {
                    unset($webp);
                    $output->writeln(sprintf('<error>Failed to write %s</error>', $newPublicPath));
                    continue;
                }
            }
            unset($webp);

            $replacements[$publicPath] = $newPublicPath;
            ++$converted;
            $bytesBefore += $originalSize;
            $bytesAfter += $newSize;

            $output->writeln(sprintf(
                '%s %s (%.1f KB -> %.1f KB)',
                $apply ? 'Converted' : 'Would convert',
                $publicPath,
                $originalSize / 1024,
                $newSize / 1024,
            ));
        }

        if ($apply && [] !== $replacements) {
            $this->updateDatabaseReferences($replacements);
        }

        $savedMb = ($bytesBefore - $bytesAfter) / 1024 / 1024;
        $output->writeln(sprintf(
            '<info>%s %d image(s) (scanned: %d, skipped: %d). Total: %.2f MB -> %.2f MB (saved %.2f MB).</info>',
            $apply ? 'Optimized' : 'Dry run: would optimize',
            $converted,
            $scanned,
            $skipped,
            $bytesBefore / 1024 / 1024,
            $bytesAfter / 1024 / 1024,
            $savedMb,
        ));

        if (!$apply) {
            $output->writeln('Nothing was written. Re-run with --apply to write WebP files and update database references.');
        } elseif ([] !== $replacements) {
            $output->writeln('Run `php bin/console app:storefront:index-search` if any product image paths changed.');
        }

        return Command::SUCCESS;
    }

    /**
     * Collects every unique `/uploads/...` path referenced in the storefront database tables.
     *
     * @return list<string>
     */
    private function referencedPaths(): array
    {
        $set = [];

        foreach ($this->connection->fetchFirstColumn('SELECT DISTINCT image_path FROM storefront_banner_image WHERE image_path IS NOT NULL') as $path) {
            if (is_string($path)) {
                $set[$path] = true;
            }
        }

        foreach ($this->connection->fetchFirstColumn('SELECT DISTINCT image_path FROM storefront_product_view WHERE image_path IS NOT NULL') as $path) {
            if (is_string($path)) {
                $set[$path] = true;
            }
        }

        foreach ($this->connection->fetchFirstColumn('SELECT additional_images FROM storefront_product_view WHERE additional_images IS NOT NULL') as $json) {
            if (!is_string($json)) {
                continue;
            }
            $decoded = json_decode($json, true);
            if (!is_array($decoded)) {
                continue;
            }
            foreach ($decoded as $item) {
                if (is_string($item)) {
                    $set[$item] = true;
                }
            }
        }

        foreach ($this->connection->fetchFirstColumn('SELECT DISTINCT image_path FROM storefront_brand WHERE image_path IS NOT NULL') as $path) {
            if (is_string($path)) {
                $set[$path] = true;
            }
        }

        foreach ($this->connection->fetchFirstColumn('SELECT subcategories FROM storefront_category WHERE subcategories IS NOT NULL') as $json) {
            if (!is_string($json)) {
                continue;
            }
            $decoded = json_decode($json, true);
            if (is_array($decoded)) {
                $this->collectCategoryImages($decoded, $set);
            }
        }

        $paths = array_keys($set);
        sort($paths);

        return $paths;
    }

    /**
     * @param array<mixed>        $nodes
     * @param array<string, true> $set
     */
    private function collectCategoryImages(array $nodes, array &$set): void
    {
        foreach ($nodes as $node) {
            if (!is_array($node)) {
                continue;
            }
            $image = $node['image'] ?? null;
            if (is_string($image)) {
                $set[$image] = true;
            }
            $children = $node['children'] ?? null;
            if (is_array($children)) {
                $this->collectCategoryImages($children, $set);
            }
        }
    }

    /** @param array<string, string> $replacements */
    private function updateDatabaseReferences(array $replacements): void
    {
        $this->connection->transactional(function () use ($replacements): void {
            foreach ($replacements as $old => $new) {
                $this->connection->executeStatement(
                    'UPDATE storefront_banner_image SET image_path = :new WHERE image_path = :old',
                    ['old' => $old, 'new' => $new],
                );
                $this->connection->executeStatement(
                    'UPDATE storefront_product_view SET image_path = :new WHERE image_path = :old',
                    ['old' => $old, 'new' => $new],
                );
                $this->connection->executeStatement(
                    'UPDATE storefront_brand SET image_path = :new WHERE image_path = :old',
                    ['old' => $old, 'new' => $new],
                );
            }

            $productRows = $this->connection->fetchAllAssociative(
                'SELECT id, additional_images FROM storefront_product_view WHERE additional_images IS NOT NULL',
            );
            foreach ($productRows as $row) {
                $raw = $row['additional_images'] ?? null;
                if (!is_string($raw)) {
                    continue;
                }
                $decoded = json_decode($raw, true);
                if (!is_array($decoded)) {
                    continue;
                }
                $changed = false;
                $updated = [];
                foreach ($decoded as $item) {
                    if (is_string($item) && isset($replacements[$item])) {
                        $updated[] = $replacements[$item];
                        $changed = true;
                    } else {
                        $updated[] = $item;
                    }
                }
                if ($changed) {
                    $this->connection->executeStatement(
                        'UPDATE storefront_product_view SET additional_images = :images WHERE id = :id',
                        ['id' => $row['id'], 'images' => json_encode($updated, JSON_THROW_ON_ERROR)],
                    );
                }
            }

            $categoryRows = $this->connection->fetchAllAssociative(
                'SELECT slug, subcategories FROM storefront_category WHERE subcategories IS NOT NULL',
            );
            foreach ($categoryRows as $row) {
                $raw = $row['subcategories'] ?? null;
                if (!is_string($raw)) {
                    continue;
                }
                $decoded = json_decode($raw, true);
                if (!is_array($decoded)) {
                    continue;
                }
                $changed = false;
                $updated = $this->replaceCategoryImages($decoded, $replacements, $changed);
                if ($changed) {
                    $this->connection->executeStatement(
                        'UPDATE storefront_category SET subcategories = :subs WHERE slug = :slug',
                        ['slug' => $row['slug'], 'subs' => json_encode($updated, JSON_THROW_ON_ERROR)],
                    );
                }
            }
        });
    }

    /**
     * @param array<mixed>          $nodes
     * @param array<string, string> $replacements
     *
     * @return array<mixed>
     */
    private function replaceCategoryImages(array $nodes, array $replacements, bool &$changed): array
    {
        foreach ($nodes as $index => $node) {
            if (!is_array($node)) {
                continue;
            }
            $image = $node['image'] ?? null;
            if (is_string($image) && isset($replacements[$image])) {
                $node['image'] = $replacements[$image];
                $changed = true;
            }
            $children = $node['children'] ?? null;
            if (is_array($children)) {
                $node['children'] = $this->replaceCategoryImages($children, $replacements, $changed);
            }
            $nodes[$index] = $node;
        }

        return $nodes;
    }

    private function isConvertiblePath(string $path): bool
    {
        if (!str_starts_with($path, '/uploads/') || str_contains($path, '..')) {
            return false;
        }

        return 1 === preg_match('/\.(jpe?g|png)$/i', $path);
    }

    private function toWebp(string $bytes, int $maxDimension, int $quality): ?string
    {
        $info = @getimagesizefromstring($bytes);
        if (false === $info || $info[0] <= 0 || $info[1] <= 0 || ($info[0] * $info[1]) > 60_000_000) {
            return null;
        }

        $source = @imagecreatefromstring($bytes);
        unset($bytes);
        if (false === $source) {
            return null;
        }

        $width = imagesx($source);
        $height = imagesy($source);
        $target = $source;

        if ($width > $maxDimension || $height > $maxDimension) {
            $scale = min($maxDimension / $width, $maxDimension / $height);
            $newWidth = max(1, (int) round($width * $scale));
            $newHeight = max(1, (int) round($height * $scale));
            $resized = imagecreatetruecolor($newWidth, $newHeight);
            if (false !== $resized) {
                imagealphablending($resized, false);
                imagesavealpha($resized, true);
                $transparent = imagecolorallocatealpha($resized, 0, 0, 0, 127);
                if (false !== $transparent) {
                    imagefilledrectangle($resized, 0, 0, $newWidth, $newHeight, $transparent);
                }
                imagecopyresampled($resized, $source, 0, 0, 0, 0, $newWidth, $newHeight, $width, $height);
                $target = $resized;
                unset($source);
            }
        } else {
            imagepalettetotruecolor($target);
            imagealphablending($target, true);
            imagesavealpha($target, true);
        }

        $tmpFile = tempnam(sys_get_temp_dir(), 'optwebp-');
        if (false === $tmpFile) {
            unset($target, $resized);

            return null;
        }

        try {
            $ok = @imagewebp($target, $tmpFile, $quality);
            unset($target, $resized);
            if (!$ok) {
                return null;
            }

            $result = file_get_contents($tmpFile);

            return false === $result || '' === $result ? null : $result;
        } finally {
            @unlink($tmpFile);
        }
    }
}
