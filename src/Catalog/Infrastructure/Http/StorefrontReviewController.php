<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Http;

use App\Catalog\Application\Command\SubmitProductReview;
use App\Catalog\Application\Query\ListProductReviews;
use App\Catalog\Domain\Model\ProductNotReviewableException;
use App\Catalog\Domain\Model\ReviewStatus;
use App\Catalog\Infrastructure\ReadModel\ProductReviewsPage;
use App\Identity\Infrastructure\Security\CustomerUser;
use App\Shared\Application\Pagination\InvalidCursorException;
use App\Shared\Infrastructure\Http\ListQueryParams;
use App\Shared\Infrastructure\Http\MessengerQuery;
use App\Shared\Infrastructure\Http\RateLimitChecker;
use Symfony\Component\DependencyInjection\Attribute\Target;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Messenger\Exception\HandlerFailedException;
use Symfony\Component\Messenger\MessageBusInterface;
use Symfony\Component\RateLimiter\RateLimiterFactoryInterface;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\CurrentUser;
use Symfony\Component\Uid\Uuid;

#[Route('/api/v1/storefront/products/{slug}/reviews')]
final class StorefrontReviewController
{
    public function __construct(
        private MessageBusInterface $commandBus,
        private MessengerQuery $queries,
        #[Target('review_submission')]
        private RateLimiterFactoryInterface $reviewSubmissionLimiter,
        private RateLimitChecker $rateLimitChecker,
    ) {
    }

    #[Route('', name: 'storefront_reviews_list', methods: ['GET'])]
    public function list(string $slug, Request $request): JsonResponse
    {
        try {
            /** @var ProductReviewsPage|null $page */
            $page = $this->queries->dispatch(new ListProductReviews(
                $slug,
                ListQueryParams::cursor($request, ListProductReviews::DEFAULT_LIMIT, ListProductReviews::MAX_LIMIT),
                ListQueryParams::intOrNull($request, 'rating'),
            ));
        } catch (HandlerFailedException $e) {
            $previous = $e->getPrevious();
            if ($previous instanceof InvalidCursorException) {
                return new JsonResponse(['error' => 'Invalid cursor'], Response::HTTP_BAD_REQUEST);
            }

            throw $e;
        }

        // QRY-004: the handler refuses a product the storefront hides, so the edge only translates
        // its answer — a review of a hidden product is not a page with zero items, it does not exist.
        if (null === $page) {
            return new JsonResponse(['error' => 'Product not found'], Response::HTTP_NOT_FOUND);
        }

        // Keep averageRating a float even when it is 0.0 (a product without reviews).
        return (new JsonResponse())
            ->setEncodingOptions(\JSON_PRESERVE_ZERO_FRACTION)
            ->setData(['slug' => $slug] + $page->toArray());
    }

    #[Route('', name: 'storefront_reviews_create', methods: ['POST'])]
    public function create(string $slug, Request $request, #[CurrentUser] ?CustomerUser $user): JsonResponse
    {
        // F1 R3 — cap review submission rate per IP.
        if (null !== $limitResponse = $this->rateLimitChecker->check($this->reviewSubmissionLimiter, $request)) {
            return $limitResponse;
        }

        /** @var array<string, mixed> $body */
        $body = json_decode($request->getContent(), true) ?? [];

        $author = null;
        if (null === $user) {
            $author = is_string($body['author'] ?? null) ? trim($body['author']) : '';
            if ('' === $author) {
                return new JsonResponse(['error' => 'author name required'], Response::HTTP_BAD_REQUEST);
            }
        }

        $comment = is_string($body['comment'] ?? null) ? trim($body['comment']) : '';
        if ('' === $comment) {
            return new JsonResponse(['error' => 'comment required'], Response::HTTP_BAD_REQUEST);
        }

        $rating = filter_var($body['rating'] ?? null, \FILTER_VALIDATE_INT);
        if (false === $rating || $rating < 1 || $rating > 5) {
            return new JsonResponse(['error' => 'rating must be between 1 and 5'], Response::HTTP_BAD_REQUEST);
        }

        $id = Uuid::v7()->toRfc4122();

        try {
            $this->commandBus->dispatch(new SubmitProductReview(
                $id,
                $slug,
                $author,
                $rating,
                $comment,
                $user?->getId(),
            ));
        } catch (HandlerFailedException $e) {
            $previous = $e->getPrevious();

            // QRY-004: the command handler refuses a product the storefront hides; the edge only
            // translates that refusal, so the predicate is not restated here.
            if ($previous instanceof ProductNotReviewableException) {
                return new JsonResponse(['error' => 'Product not found'], Response::HTTP_NOT_FOUND);
            }

            throw $e;
        }

        return new JsonResponse(['id' => $id, 'status' => ReviewStatus::PENDING], Response::HTTP_CREATED);
    }
}
