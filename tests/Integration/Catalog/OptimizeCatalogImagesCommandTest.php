<?php

declare(strict_types=1);

namespace App\Tests\Integration\Catalog;

use App\Catalog\Infrastructure\Console\OptimizeCatalogImagesCommand;
use Doctrine\DBAL\Connection;
use Symfony\Bundle\FrameworkBundle\Test\KernelTestCase;
use Symfony\Component\Console\Tester\CommandTester;

final class OptimizeCatalogImagesCommandTest extends KernelTestCase
{
    private const string SLUG = 'it-optimize-image-product';
    private const string BRAND = 'ItOptimizeImageBrand';

    private string $tempProjectDir = '';
    private ?Connection $connection = null;

    protected function setUp(): void
    {
        self::bootKernel();
        /** @var Connection $connection */
        $connection = static::getContainer()->get(Connection::class);
        $this->connection = $connection;

        $this->tempProjectDir = sys_get_temp_dir().'/optimize-images-test-'.bin2hex(random_bytes(6));
        mkdir($this->tempProjectDir.'/public/uploads/products', 0o755, true);
        mkdir($this->tempProjectDir.'/public/uploads/brands', 0o755, true);
        $this->cleanDb();
    }

    protected function tearDown(): void
    {
        $this->cleanDb();
        $this->removeDirectory($this->tempProjectDir);
        $this->connection = null;
        parent::tearDown();
    }

    public function testDryRunReportsAndApplyConvertsOversizedPngToWebp(): void
    {
        if (!function_exists('imagecreatefromstring') || !function_exists('imagewebp')) {
            self::markTestSkipped('PHP GD with WebP support is not available in this environment.');
        }

        $productPath = '/uploads/products/it-big-product.png';
        $brandPath = '/uploads/brands/it-big-brand.png';
        $this->writeNoisyPng($this->tempProjectDir.'/public'.$productPath, 1400, 900);
        $this->writeNoisyPng($this->tempProjectDir.'/public'.$brandPath, 800, 800);

        $connection = $this->db();
        Support\CatalogRow::product($connection, self::SLUG, 'APPROVED', [
            'image_path' => $productPath,
            'additional_images' => json_encode([$productPath], JSON_THROW_ON_ERROR),
        ]);
        $connection->insert('storefront_brand', [
            'name' => self::BRAND,
            'image_path' => $brandPath,
            'approval_status' => 'APPROVED',
        ]);

        $command = new OptimizeCatalogImagesCommand($connection, $this->tempProjectDir);

        $dryRun = new CommandTester($command);
        $dryRun->execute(['--min-kb' => '1']);
        self::assertSame(0, $dryRun->getStatusCode());
        self::assertStringContainsString('Dry run: would optimize 2', $dryRun->getDisplay());
        self::assertFileDoesNotExist($this->tempProjectDir.'/public/uploads/products/it-big-product.webp');
        self::assertSame(
            $productPath,
            $connection->fetchOne('SELECT image_path FROM storefront_product_view WHERE slug = :s', ['s' => self::SLUG]),
        );

        $apply = new CommandTester($command);
        $apply->execute(['--apply' => true, '--min-kb' => '1']);
        self::assertSame(0, $apply->getStatusCode());
        self::assertStringContainsString('Optimized 2 image(s)', $apply->getDisplay());
        self::assertFileExists($this->tempProjectDir.'/public/uploads/products/it-big-product.png');
        self::assertFileExists($this->tempProjectDir.'/public/uploads/products/it-big-product.webp');
        self::assertFileExists($this->tempProjectDir.'/public/uploads/brands/it-big-brand.webp');

        self::assertSame(
            '/uploads/products/it-big-product.webp',
            $connection->fetchOne('SELECT image_path FROM storefront_product_view WHERE slug = :s', ['s' => self::SLUG]),
        );
        self::assertSame(
            '["\/uploads\/products\/it-big-product.webp"]',
            $connection->fetchOne('SELECT additional_images FROM storefront_product_view WHERE slug = :s', ['s' => self::SLUG]),
        );
        self::assertSame(
            '/uploads/brands/it-big-brand.webp',
            $connection->fetchOne('SELECT image_path FROM storefront_brand WHERE name = :n', ['n' => self::BRAND]),
        );
    }

    /**
     * @param int<1, max> $width
     * @param int<1, max> $height
     */
    private function writeNoisyPng(string $path, int $width, int $height): void
    {
        $image = imagecreatetruecolor($width, $height);
        self::assertNotFalse($image);

        for ($y = 0; $y < $height; $y += 20) {
            for ($x = 0; $x < $width; $x += 20) {
                $color = imagecolorallocate($image, ($x * 3) % 255, ($y * 5) % 255, ($x + $y) % 255);
                if (false !== $color) {
                    imagefilledrectangle($image, $x, $y, $x + 19, $y + 19, $color);
                }
            }
        }

        self::assertTrue(imagepng($image, $path, 0));
    }

    private function cleanDb(): void
    {
        $connection = $this->db();
        $connection->executeStatement('DELETE FROM storefront_product_view WHERE slug = :s', ['s' => self::SLUG]);
        $connection->executeStatement('DELETE FROM storefront_brand WHERE name = :n', ['n' => self::BRAND]);
    }

    private function removeDirectory(string $dir): void
    {
        if ('' === $dir || !is_dir($dir)) {
            return;
        }

        $items = scandir($dir);
        if (false === $items) {
            return;
        }

        foreach ($items as $item) {
            if ('.' === $item || '..' === $item) {
                continue;
            }
            $full = $dir.'/'.$item;
            if (is_dir($full)) {
                $this->removeDirectory($full);
            } else {
                unlink($full);
            }
        }

        rmdir($dir);
    }

    private function db(): Connection
    {
        if (null === $this->connection) {
            throw new \LogicException('Database connection is not initialized.');
        }

        return $this->connection;
    }
}
