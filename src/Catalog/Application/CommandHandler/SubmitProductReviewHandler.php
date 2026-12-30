<?php

declare(strict_types=1);

namespace App\Catalog\Application\CommandHandler;

use App\Catalog\Application\Command\SubmitProductReview;
use App\Catalog\Application\Port\ProductReviewStore;
use App\Catalog\Application\Port\ProductVisibilityPort;
use App\Catalog\Application\Port\ReviewAuthorDirectory;
use App\Catalog\Domain\Model\ProductNotReviewableException;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

/**
 * A review is public content about a product, so the write is bound to the same visibility as the
 * product detail: the predicate is checked here, where the row is written, and answered as
 * not-found (spec-run-12 R17, QRY-004).
 *
 * A signed-in reviewer is published under the account name, never the name typed in the request;
 * a guest keeps the name they typed. Every new row starts pending moderation.
 */
#[AsMessageHandler(bus: 'command.bus')]
final class SubmitProductReviewHandler
{
    public function __construct(
        private readonly ProductVisibilityPort $visibility,
        private readonly ProductReviewStore $reviews,
        private readonly ReviewAuthorDirectory $authors,
    ) {
    }

    public function __invoke(SubmitProductReview $command): void
    {
        if (!$this->visibility->isPubliclyVisible($command->slug)) {
            throw ProductNotReviewableException::forSlug($command->slug);
        }

        $authorName = $command->authorName;
        $authorUserId = null;

        if (null !== $command->authorUserId) {
            $identity = $this->authors->find($command->authorUserId);
            if (null === $identity) {
                throw new \LogicException(sprintf('Reviewer account "%s" was not found.', $command->authorUserId));
            }

            $profileName = trim($identity->name);
            $authorName = '' === $profileName ? $identity->email : $profileName;
            $authorUserId = $command->authorUserId;
        }

        if (null === $authorName || '' === trim($authorName)) {
            throw new \InvalidArgumentException('A guest review requires an author name.');
        }

        $this->reviews->store(
            $command->id,
            $command->slug,
            trim($authorName),
            $command->rating,
            $command->comment,
            $authorUserId,
        );
    }
}
