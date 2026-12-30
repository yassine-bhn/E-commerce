# Product review moderation

## Goal

A product review stays off the shop until an admin approves it. A guest types a display name. A signed-in customer is published under the account name, and that name cannot be changed on the form or by the request body.

## Storage

`storefront_product_review` keeps one row per review and gains:

- `status`: `pending`, `approved`, or `rejected`. A new row is `pending`.
- `author_user_id`: the customer id when the author is signed in, otherwise null.
- `reviewed_by`: the admin customer id of the last decision, otherwise null.
- `reviewed_at`: the time of the last decision, otherwise null.

The migration sets every existing row to `approved`, so reviews that are already public stay public.

An index on `(status, created_at DESC, id DESC)` serves the admin list.

## Public shop

`GET /api/v1/storefront/products/{slug}/reviews` counts, averages, and lists only `approved` rows. Pending and rejected rows are absent from the list, the average, and the count. A hidden product still answers not found.

The product card and the product header read `rating` and `reviews` on `storefront_product_view`. Approving or rejecting a review recomputes those two columns from the approved rows of that product: `reviews` is the count, `rating` is the average rounded to one decimal. When no approved review remains, both are `0`.

## Submit

`POST /api/v1/storefront/products/{slug}/reviews` still requires a comment and a rating from 1 to 5, and it keeps the existing per-IP rate limit.

- A guest must send a non-empty `author`. `author_user_id` is null.
- A signed-in customer is named from `customer_profile.name` for that account. When that name is empty, the stored name is the account email. The `author` field in the body is ignored. `author_user_id` is the customer id.
- The created row is `pending`. The response is `201` with `{ "id", "status": "pending" }`.
- An empty comment, a missing guest name, or a rating outside 1–5 is `400`. A hidden product is `404`.

The product form locks the name field when a customer is signed in and fills it with the account name. After a successful send, the new review is not shown in the list. The shopper sees: « Votre avis a été envoyé et sera publié après validation. »

## Admin Avis tab

The shop admin dashboard gains an `Avis` tab beside the existing sections. `ROLE_ADMIN` and `ROLE_SUPER_ADMIN` both see it. The backend authorizes the same two roles on `/api/v1/admin/**`.

The tab opens on pending reviews. Filters are pending, approved, rejected, and all. Each row shows the product name (the slug when the product name is missing), the author, whether the author is a guest or an account, the stars, the comment, the date, and the status.

Actions:

- Approve sets `approved`, records the admin and the time, and refreshes that product's public rating and count.
- Reject sets `rejected`, records the admin and the time, and refreshes the rating and count so a previously public review disappears.
- Approving a rejected review, or rejecting an approved one, is allowed.
- Repeating the current status is a no-op and answers `200`.
- An unknown review id answers `404`.

## API

- `GET /api/v1/admin/reviews` — query, DBAL only. Optional `status` filter and the existing cursor pager.
- `POST /api/v1/admin/reviews/{id}/approve` — command, the transaction boundary.
- `POST /api/v1/admin/reviews/{id}/reject` — command, the transaction boundary.

## Tests

- A pending review is absent from the public list, the average, and the count.
- Approval makes that review public and updates `storefront_product_view.rating` and `reviews`.
- Rejection removes it from the public list and updates the same columns.
- A signed-in submission stores the profile name when the body sends a different author.
- A guest submission stores the typed name and a null `author_user_id`.
- Existing rows remain `approved` after the migration.

## Branches

The API work lives on `feature/review-moderation` in the ecommerce repository. The shop form and the Avis tab live on `feature/review-moderation` in the storefront repository.
