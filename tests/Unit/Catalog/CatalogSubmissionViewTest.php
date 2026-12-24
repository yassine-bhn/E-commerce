<?php

declare(strict_types=1);

namespace App\Tests\Unit\Catalog;

use App\Catalog\Domain\Model\CatalogSubmissionKind;
use App\Catalog\Infrastructure\ReadModel\CatalogSubmissionView;
use PHPUnit\Framework\TestCase;

final class CatalogSubmissionViewTest extends TestCase
{
    public function testProductRowExposesImageAndAdditionalImages(): void
    {
        $view = CatalogSubmissionView::fromRow(CatalogSubmissionKind::Product, [
            'slug' => '000050',
            'label' => 'TUBE PVC SOUPLE D50',
            'approval_status' => 'PENDING_APPROVAL',
            'submitted_by' => 'user-1',
            'submitted_at' => '2026-12-24T17:00:00+00:00',
            'reviewed_by' => null,
            'reviewed_at' => null,
            'rejection_reason' => null,
            'published' => false,
            'category_slug' => 'plomberie',
            'image_path' => '/uploads/products/tube-pvc.jpg',
            'additional_images' => json_encode(['/uploads/products/tube-pvc-2.jpg']),
        ]);

        $api = $view->toApi();

        self::assertSame('/uploads/products/tube-pvc.jpg', $api['image']);
        self::assertSame(['/uploads/products/tube-pvc-2.jpg'], $api['additionalImages']);
    }

    public function testBlankImagePathNormalizesToNull(): void
    {
        $view = CatalogSubmissionView::fromRow(CatalogSubmissionKind::Product, [
            'slug' => '000051',
            'label' => 'SANS PHOTO',
            'approval_status' => 'PENDING_APPROVAL',
            'submitted_by' => null,
            'submitted_at' => null,
            'reviewed_by' => null,
            'reviewed_at' => null,
            'rejection_reason' => null,
            'published' => false,
            'category_slug' => 'plomberie',
            'image_path' => '   ',
            'additional_images' => null,
        ]);

        $api = $view->toApi();

        self::assertNull($api['image']);
        self::assertSame([], $api['additionalImages']);
    }
}
