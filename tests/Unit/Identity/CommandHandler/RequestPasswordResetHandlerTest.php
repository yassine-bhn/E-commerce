<?php

declare(strict_types=1);

namespace App\Tests\Unit\Identity\CommandHandler;

use App\Identity\Application\Command\RequestPasswordReset;
use App\Identity\Application\CommandHandler\RequestPasswordResetHandler;
use App\Identity\Application\Port\PasswordResetStore;
use App\Identity\Application\Port\PasswordResetTokenStore;
use PHPUnit\Framework\TestCase;
use Psr\Log\LoggerInterface;
use Symfony\Component\Mailer\MailerInterface;
use Symfony\Component\Mime\Email;

final class RequestPasswordResetHandlerTest extends TestCase
{
    public function testIssuesTheHashOfTheSixDigitCodeSentToTheCustomer(): void
    {
        $passwords = $this->createMock(PasswordResetStore::class);
        $passwords->expects(self::once())->method('customerByEmail')->with('customer@example.com')->willReturn([
            'id' => 'customer-id',
            'email' => 'customer@example.com',
        ]);

        $hash = '';
        $tokens = $this->createMock(PasswordResetTokenStore::class);
        $tokens->expects(self::once())->method('invalidateActive')->with('customer-id');
        $tokens->expects(self::once())->method('issue')->with('customer-id', self::callback(
            static function (string $value) use (&$hash): bool {
                $hash = $value;

                return true;
            },
        ));

        $mailer = $this->createMock(MailerInterface::class);
        $mailer->expects(self::once())->method('send')->with(self::callback(
            static function (Email $message) use (&$hash): bool {
                $body = $message->getTextBody();
                self::assertIsString($body);
                self::assertSame(1, preg_match('~/reset-password\?token=(\d{6})~', $body, $matches));
                self::assertSame(hash('sha256', $matches[1] ?? ''), $hash);

                return true;
            },
        ));
        $logger = $this->createMock(LoggerInterface::class);
        $logger->expects(self::never())->method('info');

        $handler = new RequestPasswordResetHandler($passwords, $tokens, $mailer, $logger, 'https://example.com', 'prod');
        $handler(new RequestPasswordReset('customer@example.com'));
    }
}
