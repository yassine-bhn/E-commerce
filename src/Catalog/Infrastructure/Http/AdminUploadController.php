<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Http;

use Symfony\Component\DependencyInjection\Attribute\Autowire;
use Symfony\Component\HttpFoundation\File\UploadedFile;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;
use Symfony\Component\Security\Http\Attribute\IsGranted;
use Symfony\Component\Uid\Uuid;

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

    /** Maximum stored width/height per upload folder when GD is available. */
    private const array MAX_DIMENSIONS = [
        'banner' => 1600,
        'products' => 1200,
        'categories' => 800,
        'brands' => 512,
    ];

    private const int WEBP_QUALITY = 82;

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

        $bytes = file_get_contents($file->getPathname());
        if (false === $bytes) {
            $name = Uuid::v7()->toRfc4122().'.'.$extension;
            $file->move($directory, $name);
            $path = '/uploads/'.$folder.'/'.$name;

            return new JsonResponse([
                'path' => $path,
                'url' => $request->getSchemeAndHttpHost().$path,
            ], Response::HTTP_CREATED);
        }

        $path = $this->storeOptimizedImage($bytes, $extension, $directory, $folder);
        if (null === $path) {
            return new JsonResponse(['error' => 'Failed to store the uploaded image.'], Response::HTTP_INTERNAL_SERVER_ERROR);
        }

        return new JsonResponse([
            'path' => $path,
            'url' => $request->getSchemeAndHttpHost().$path,
        ], Response::HTTP_CREATED);
    }

    /**
     * Resizes oversized uploads and converts them to WebP when GD is available, keeping the
     * smaller of the original or optimized bytes so images never bloat.
     */
    private function storeOptimizedImage(string $bytes, string $extension, string $directory, string $folder): ?string
    {
        $id = Uuid::v7()->toRfc4122();
        $optimized = $this->optimizeToWebp($bytes, self::MAX_DIMENSIONS[$folder] ?? 1200);

        if (null !== $optimized && strlen($optimized) < strlen($bytes)) {
            $name = $id.'.webp';
            if (false !== file_put_contents($directory.'/'.$name, $optimized)) {
                return '/uploads/'.$folder.'/'.$name;
            }
        }

        $name = $id.'.'.$extension;
        if (false === file_put_contents($directory.'/'.$name, $bytes)) {
            return null;
        }

        return '/uploads/'.$folder.'/'.$name;
    }

    private function optimizeToWebp(string $bytes, int $maxDimension): ?string
    {
        if (!function_exists('imagecreatefromstring') || !function_exists('imagewebp')) {
            return null;
        }

        $source = @imagecreatefromstring($bytes);
        if (false === $source) {
            return null;
        }

        $width = imagesx($source);
        $height = imagesy($source);
        $target = $source;

        if ($width > $maxDimension || $height > $maxDimension) {
            $scale = min($maxDimension / $width, $maxDimension / $height);
            $newWidth = max(1, (int) round($width * $scale));
            $newHeight = max(1, (int) round($height * $scale));
            $resized = imagecreatetruecolor($newWidth, $newHeight);
            if (false !== $resized) {
                imagealphablending($resized, false);
                imagesavealpha($resized, true);
                $transparent = imagecolorallocatealpha($resized, 0, 0, 0, 127);
                if (false !== $transparent) {
                    imagefilledrectangle($resized, 0, 0, $newWidth, $newHeight, $transparent);
                }
                imagecopyresampled($resized, $source, 0, 0, 0, 0, $newWidth, $newHeight, $width, $height);
                $target = $resized;
            }
        } else {
            imagepalettetotruecolor($target);
            imagealphablending($target, true);
            imagesavealpha($target, true);
        }

        ob_start();
        $ok = imagewebp($target, null, self::WEBP_QUALITY);
        $result = ob_get_clean();

        if (!$ok || false === $result || '' === $result) {
            return null;
        }

        return $result;
    }
}
