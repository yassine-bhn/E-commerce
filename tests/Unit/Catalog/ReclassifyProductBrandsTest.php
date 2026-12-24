<?php

declare(strict_types=1);

namespace App\Tests\Unit\Catalog;

use App\Catalog\Infrastructure\Console\ReclassifyProductBrandsCommand;
use PHPUnit\Framework\TestCase;

final class ReclassifyProductBrandsTest extends TestCase
{
    public function testClassifiesMotherMarquesAndNoMarque(): void
    {
        self::assertSame('NOBILIS', ReclassifyProductBrandsCommand::classify('MITIGEUR LAVABO', 'CBM'));
        self::assertSame('NOBILIS', ReclassifyProductBrandsCommand::classify('MITIGEUR AD147', 'CBM (COMPTOIR BAGNO ET MATERIAUX )'));
        self::assertSame('SOPAL', ReclassifyProductBrandsCommand::classify('ROBINET PRISE EN CHARGE GAZ DN20 D25 SOP', 'SLC'));
        self::assertSame('SOPAL', ReclassifyProductBrandsCommand::classify('MITIGEUR BIZERTE', 'ERIS'));
        self::assertSame('SANINDUSA', ReclassifyProductBrandsCommand::classify('CUVETTE SANINDUSA', 'STE EQUIBAT'));
        self::assertSame('ASTRAL POOL', ReclassifyProductBrandsCommand::classify('POMPE VICTORIA SILENT 1.5CV', 'STGE'));
        self::assertSame('LEA PUMP', ReclassifyProductBrandsCommand::classify('POMPE JET INOX EKJ 602SA', 'GENERAL METAL'));
        self::assertSame('EMAUX', ReclassifyProductBrandsCommand::classify('CASCADE EMAUX 0M60', 'STGE'));
        self::assertSame('FONDITAL', ReclassifyProductBrandsCommand::classify('SECHE SERVIETTE FONDITAL 80/45', 'SOTUCHAUF'));
        self::assertSame('BAXI', ReclassifyProductBrandsCommand::classify('CHAUDIERE BAXI 24KW', 'STE EQUIBAT'));
        self::assertSame('EJIM', ReclassifyProductBrandsCommand::classify('RACCORD RESERVOIR EJIM', 'SLC'));
        self::assertSame('', ReclassifyProductBrandsCommand::classify('TUBE PVC SOUPLE D50', 'FILDAIR'));
        self::assertSame('', ReclassifyProductBrandsCommand::classify('CUIVRE FRIGOROFIQUE ISOLE 1/2 1M', 'SLC'));
    }
}
