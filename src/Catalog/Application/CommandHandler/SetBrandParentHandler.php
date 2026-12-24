<?php

declare(strict_types=1);

namespace App\Catalog\Application\CommandHandler;

use App\Catalog\Application\Command\SetBrandParent;
use App\Catalog\Application\Port\BrandParentStore;
use App\Shared\Application\Port\ProductSearchIndexPort;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

#[AsMessageHandler(bus: 'command.bus')]
final class SetBrandParentHandler
{
    public function __construct(
        private readonly BrandParentStore $brands,
        private readonly ProductSearchIndexPort $search,
    ) {
    }

    public function __invoke(SetBrandParent $command): void
    {
        $slugs = $this->brands->setParent(
            $command->name,
            $command->parentBrand,
            $command->actorId,
            $command->actorIsSuperAdmin,
        );

        foreach ($slugs as $slug) {
            $this->search->sync($slug);
        }
    }
}
