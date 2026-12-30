<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Http;

use Symfony\Component\DependencyInjection\Attribute\Autowire;
use Symfony\Component\HttpClient\HttpClient;
use Symfony\Component\HttpFoundation\File\UploadedFile;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\IsGranted;
use Symfony\Component\Uid\Uuid;
use Symfony\Contracts\HttpClient\Exception\TransportExceptionInterface;

/**
 * Stores a product image under public/uploads/products and returns its public URL.
 * Only real JPEG / PNG / WebP files are accepted: the type is detected from the file
 * content, never from the client-supplied name or MIME type.
 */
#[Route('/api/v1/admin/catalog/uploads')]
#[IsGranted('ROLE_ADMIN')]
final class AdminUploadController
{
    private const int MAX_BYTES = 2 * 1024 * 1024;

    private const array EXTENSIONS = [
        'image/jpeg' => 'jpg',
        'image/png' => 'png',
        'image/webp' => 'webp',
    ];

    /** Sub-folders of public/uploads the dashboard may write to (the banner only accepts /uploads/ references). */
    private const array FOLDERS = ['products', 'banner', 'brands', 'categories'];

    public function __construct(
        #[Autowire('%kernel.project_dir%')]
        private string $projectDir,
    ) {
    }

    #[Route('', name: 'admin_catalog_upload_image', methods: ['POST'])]
    public function upload(Request $request): JsonResponse
    {
        $file = $request->files->get('file');
        if (!$file instanceof UploadedFile) {
            return new JsonResponse(['error' => 'A "file" field is required.'], Response::HTTP_BAD_REQUEST);
        }

        if (!$file->isValid()) {
            return new JsonResponse(['error' => 'The upload failed: '.$file->getErrorMessage()], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $size = $file->getSize();
        if (false === $size || $size > self::MAX_BYTES) {
            return new JsonResponse(['error' => 'The image must not exceed 2 MB.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $mime = (string) $file->getMimeType();
        $extension = self::EXTENSIONS[$mime] ?? null;
        if (null === $extension) {
            return new JsonResponse(['error' => 'Only JPEG, PNG and WebP images are accepted.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $folder = $request->request->getString('folder', 'products');
        if (!in_array($folder, self::FOLDERS, true)) {
            return new JsonResponse(['error' => 'Unknown upload folder.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $directory = $this->projectDir.'/public/uploads/'.$folder;
        if (!is_dir($directory) && !mkdir($directory, 0o755, true) && !is_dir($directory)) {
            return new JsonResponse(['error' => 'The upload directory is not writable.'], Response::HTTP_INTERNAL_SERVER_ERROR);
        }

        $name = Uuid::v7()->toRfc4122().'.'.$extension;
        $file->move($directory, $name);

        $path = '/uploads/'.$folder.'/'.$name;

        return new JsonResponse([
            'path' => $path,
            'url' => $request->getSchemeAndHttpHost().$path,
        ], Response::HTTP_CREATED);
    }

    #[Route('/from-url', name: 'admin_catalog_upload_image_from_url', methods: ['POST'])]
    public function uploadFromUrl(Request $request): JsonResponse
    {
        $payload = json_decode($request->getContent(), true);
        if (!is_array($payload)) {
            return new JsonResponse(['error' => 'Invalid JSON payload.'], Response::HTTP_BAD_REQUEST);
        }

        $rawUrl = is_string($payload['url'] ?? null) ? trim($payload['url']) : '';
        $folder = is_string($payload['folder'] ?? null) ? trim($payload['folder']) : 'products';

        if (!in_array($folder, self::FOLDERS, true)) {
            return new JsonResponse(['error' => 'Unknown upload folder.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        if ('' === $rawUrl || false === filter_var($rawUrl, FILTER_VALIDATE_URL)) {
            return new JsonResponse(['error' => 'Please provide a valid http(s) image URL.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $parts = parse_url($rawUrl);
        $scheme = strtolower($parts['scheme'] ?? '');
        $host = $parts['host'] ?? '';
        if (!in_array($scheme, ['http', 'https'], true) || '' === $host) {
            return new JsonResponse(['error' => 'Only http(s) image URLs are accepted.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        if (!$this->isPublicHost($host)) {
            return new JsonResponse(['error' => 'This image URL host is not allowed.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $client = HttpClient::create([
            'timeout' => 10,
            'max_duration' => 15,
            'max_redirects' => 0,
        ]);

        try {
            $response = $client->request('GET', $rawUrl, [
                'headers' => ['Accept' => 'image/jpeg,image/png,image/webp,image/*;q=0.8'],
            ]);

            $status = $response->getStatusCode();
            if ($status < 200 || $status >= 300) {
                return new JsonResponse(
                    ['error' => sprintf('Could not download the image (HTTP %d).', $status)],
                    Response::HTTP_UNPROCESSABLE_ENTITY,
                );
            }

            $contentLength = $response->getHeaders(false)['content-length'][0] ?? null;
            if (is_string($contentLength) && ctype_digit($contentLength) && (int) $contentLength > self::MAX_BYTES) {
                return new JsonResponse(['error' => 'The image must not exceed 2 MB.'], Response::HTTP_UNPROCESSABLE_ENTITY);
            }

            $bytes = '';
            foreach ($client->stream($response) as $chunk) {
                $bytes .= $chunk->getContent();
                if (strlen($bytes) > self::MAX_BYTES) {
                    $response->cancel();

                    return new JsonResponse(['error' => 'The image must not exceed 2 MB.'], Response::HTTP_UNPROCESSABLE_ENTITY);
                }
            }
        } catch (TransportExceptionInterface) {
            return new JsonResponse(['error' => 'Could not reach the image URL.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        if ('' === $bytes) {
            return new JsonResponse(['error' => 'The downloaded image is empty.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $finfo = new \finfo(\FILEINFO_MIME_TYPE);
        $mime = (string) $finfo->buffer($bytes);
        $extension = self::EXTENSIONS[$mime] ?? null;
        if (null === $extension) {
            return new JsonResponse(['error' => 'Only JPEG, PNG and WebP images are accepted.'], Response::HTTP_UNPROCESSABLE_ENTITY);
        }

        $directory = $this->projectDir.'/public/uploads/'.$folder;
        if (!is_dir($directory) && !mkdir($directory, 0o755, true) && !is_dir($directory)) {
            return new JsonResponse(['error' => 'The upload directory is not writable.'], Response::HTTP_INTERNAL_SERVER_ERROR);
        }

        $name = Uuid::v7()->toRfc4122().'.'.$extension;
        if (false === file_put_contents($directory.'/'.$name, $bytes)) {
            return new JsonResponse(['error' => 'Failed to store the downloaded image.'], Response::HTTP_INTERNAL_SERVER_ERROR);
        }

        $path = '/uploads/'.$folder.'/'.$name;

        return new JsonResponse([
            'path' => $path,
            'url' => $request->getSchemeAndHttpHost().$path,
        ], Response::HTTP_CREATED);
    }

    private function isPublicHost(string $host): bool
    {
        $unwrapped = trim($host, '[]');
        if (false !== filter_var($unwrapped, FILTER_VALIDATE_IP)) {
            return false !== filter_var($unwrapped, FILTER_VALIDATE_IP, FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE);
        }

        $ips = [];
        $v4 = gethostbynamel($unwrapped);
        if (is_array($v4)) {
            array_push($ips, ...$v4);
        }

        $v6 = @dns_get_record($unwrapped, DNS_AAAA);
        if (is_array($v6)) {
            foreach ($v6 as $record) {
                $ipv6 = $record['ipv6'] ?? null;
                if (is_string($ipv6)) {
                    $ips[] = $ipv6;
                }
            }
        }

        if ([] === $ips) {
            return false;
        }

        foreach ($ips as $ip) {
            if (false === filter_var($ip, FILTER_VALIDATE_IP, FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE)) {
                return false;
            }
        }

        return true;
    }
}
