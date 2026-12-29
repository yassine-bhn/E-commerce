<?php

declare(strict_types=1);

namespace App\Identity\Application\CommandHandler;

use App\Identity\Application\Command\RequestPasswordReset;
use App\Identity\Application\Port\PasswordResetStore;
use App\Identity\Application\Port\PasswordResetTokenStore;
use Psr\Log\LoggerInterface;
use Symfony\Component\DependencyInjection\Attribute\Autowire;
use Symfony\Component\Mailer\MailerInterface;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;
use Symfony\Component\Mime\Email;

#[AsMessageHandler(bus: 'command.bus')]
final class RequestPasswordResetHandler
{
    public function __construct(
        private PasswordResetStore $passwords,
        private PasswordResetTokenStore $tokens,
        private MailerInterface $mailer,
        private LoggerInterface $logger,
        #[Autowire('%env(STOREFRONT_APP_URL)%')]
        private string $storefrontAppUrl,
        #[Autowire('%kernel.environment%')]
        private string $environment,
    ) {
    }

    public function __invoke(RequestPasswordReset $command): void
    {
        $customer = $this->passwords->customerByEmail($command->email);

        if (null === $customer) {
            return;
        }

        $customerId = $customer['id'];
        $email = $customer['email'];

        $this->tokens->invalidateActive($customerId);

        $code = str_pad((string) random_int(0, 999999), 6, '0', STR_PAD_LEFT);
        $this->tokens->issue($customerId, hash('sha256', $code));

        $resetUrl = sprintf('%s/reset-password?token=%s', rtrim($this->storefrontAppUrl, '/'), $code);

        $message = (new Email())
            ->from('no-reply@zidaine.tn')
            ->to($email)
            ->subject('Code de réinitialisation de votre mot de passe')
            ->text(sprintf(
                "Votre code de vérification Zidane Energie est : %s\n\nSaisissez ce code sur la page de réinitialisation ou cliquez sur le lien suivant :\n%s\n\nCe code expire dans 1 heure.",
                $code,
                $resetUrl,
            ))
            ->html(sprintf(
                '<p>Votre code de vérification Zidane Energie est :</p>'
                .'<p style="font-size:28px;font-weight:700;letter-spacing:6px;margin:16px 0;">%s</p>'
                .'<p>Saisissez ce code sur la page de connexion ou <a href="%s">cliquez ici pour réinitialiser votre mot de passe</a>.</p>'
                .'<p>Ce code expire dans 1 heure. Si vous n\'êtes pas à l\'origine de cette demande, ignorez cet e-mail.</p>',
                $code,
                $resetUrl,
            ));

        $this->mailer->send($message);

        if ('prod' !== $this->environment) {
            $this->logger->info('Password reset verification code generated.', ['code' => $code, 'url' => $resetUrl]);
        }
    }
}
