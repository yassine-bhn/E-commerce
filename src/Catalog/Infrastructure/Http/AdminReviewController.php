<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Http;

use App\Catalog\Application\Command\ApproveProductReview;
use App\Catalog\Application\Command\RejectProductReview;
use App\Catalog\Application\Query\ListAdminReviews;
use App\Catalog\Domain\Model\ProductReviewNotFoundException;
use App\Catalog\Domain\Model\ReviewStatus;
use App\Identity\Infrastructure\Security\CustomerUser;
use App\Shared\Application\Pagination\CursorPage;
use App\Shared\Application\Pagination\InvalidCursorException;
use App\Shared\Infrastructure\Http\ListQueryParams;
use App\Shared\Infrastructure\Http\MessengerQuery;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Messenger\Exception\HandlerFailedException;
use Symfony\Component\Messenger\MessageBusInterface;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Core\Exception\AccessDeniedException;
use Symfony\Component\Security\Http\Attribute\CurrentUser;
use Symfony\Component\Security\Http\Attribute\IsGranted;
use Symfony\Component\Uid\Uuid;

#[Route('/api/v1/admin/reviews')]
#[IsGranted('ROLE_ADMIN')]
final class AdminReviewController
{
    private const array ADMIN_ROLES = ['ROLE_ADMIN', 'ROLE_SUPER_ADMIN'];

    public function __construct(
        private readonly MessengerQuery $queries,
        private readonly MessageBusInterface $commandBus,
    ) {
    }

    #[Route('', name: 'admin_reviews_list', methods: ['GET'])]
    public function list(Request $request, #[CurrentUser] CustomerUser $admin): JsonResponse
    {
        try {
            /** @var CursorPage $page */
            $page = $this->queries->dispatch(new ListAdminReviews(
                requesterId: $admin->getId(),
                requesterIsAdmin: [] !== array_intersect(self::ADMIN_ROLES, $admin->getRoles()),
                cursor: ListQueryParams::cursor($request, ListAdminReviews::DEFAULT_LIMIT, ListAdminReviews::MAX_LIMIT),
                status: ListQueryParams::text($request, 'status'),
            ));
        } catch (HandlerFailedException $exception) {
            $previous = $exception->getPrevious();
            if ($previous instanceof InvalidCursorException) {
                return new JsonResponse(['error' => 'Invalid cursor'], Response::HTTP_BAD_REQUEST);
            }
            if ($previous instanceof AccessDeniedException) {
                return new JsonResponse(['error' => 'This read requires a back-office role'], Response::HTTP_FORBIDDEN);
            }

            throw $exception;
        }

        return new JsonResponse($page->toArray());
    }

    #[Route('/{id}/approve', name: 'admin_review_approve', methods: ['POST'])]
    public function approve(string $id, #[CurrentUser] CustomerUser $admin): JsonResponse
    {
        return $this->decide($id, new ApproveProductReview($id, $admin->getId()), ReviewStatus::APPROVED);
    }

    #[Route('/{id}/reject', name: 'admin_review_reject', methods: ['POST'])]
    public function reject(string $id, #[CurrentUser] CustomerUser $admin): JsonResponse
    {
        return $this->decide($id, new RejectProductReview($id, $admin->getId()), ReviewStatus::REJECTED);
    }

    private function decide(string $id, object $command, string $status): JsonResponse
    {
        if (!Uuid::isValid($id)) {
            return new JsonResponse(['error' => 'Review not found'], Response::HTTP_NOT_FOUND);
        }

        try {
            $this->commandBus->dispatch($command);
        } catch (HandlerFailedException $exception) {
            $cause = $exception;
            while ($cause instanceof HandlerFailedException && null !== $cause->getPrevious()) {
                $cause = $cause->getPrevious();
            }

            if ($cause instanceof ProductReviewNotFoundException) {
                return new JsonResponse(['error' => 'Review not found'], Response::HTTP_NOT_FOUND);
            }

            throw $exception;
        }

        return new JsonResponse(['id' => $id, 'status' => $status]);
    }
}
