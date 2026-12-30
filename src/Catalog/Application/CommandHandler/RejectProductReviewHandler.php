<?php

declare(strict_types=1);

namespace App\Catalog\Application\CommandHandler;

use App\Catalog\Application\Command\RejectProductReview;
use App\Catalog\Application\Port\ProductReviewModerator;
use App\Catalog\Domain\Model\ReviewStatus;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

#[AsMessageHandler(bus: 'command.bus')]
final class RejectProductReviewHandler
{
    public function __construct(private readonly ProductReviewModerator $reviews)
    {
    }

    public function __invoke(RejectProductReview $command): void
    {
        $this->reviews->decide($command->id, ReviewStatus::REJECTED, $command->reviewerId);
    }
}
